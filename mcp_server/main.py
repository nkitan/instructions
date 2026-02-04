import uvicorn
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field
from typing import List, Optional
import asyncio

# It's good practice to use the absolute import path
# This assumes you run the server with `uvicorn mcp_server.main:app` from the project root
from mcp_server.rag import search_library, rebuild_library, analyze_query
from mcp_server.db import ensure_db_initialized, sync_from_filesystem, list_libraries, get_library
from mcp_server.skills_router import router as skills_router
from mcp_server.logging_config import get_logger

logger = get_logger(__name__)

# --- FastAPI App Initialization ---
app = FastAPI(
    title="Podlab MCP RAG Server",
    description="A server providing Retrieval-Augmented Generation (RAG) capabilities over documentation and skills.",
    version="2.0.0",
    host="0.0.0.0",
    port="8000",
)

# Include skills router
app.include_router(skills_router)

# Serve a brief static instructions page at the root
from pathlib import Path
from fastapi.responses import HTMLResponse

STATIC_INDEX = Path(__file__).parent.parent / "static" / "index.html"

@app.get("/", include_in_schema=False)
async def root():
    try:
        return HTMLResponse(STATIC_INDEX.read_text(encoding="utf-8"))
    except Exception:
        return HTMLResponse("<h1>Instructions MCP Server</h1><p>Static index not found.</p>")


@app.get("/health", summary="Service health check")
async def health():
    """Return health status for the server, DB, embedding model, and GPU availability."""
    # DB checks
    try:
        ensure_db_initialized()
        libs = list_libraries()
        db_ok = True
        libs_count = len(libs)
    except Exception as e:
        db_ok = False
        libs_count = 0

    # Embedding model checks
    from mcp_server.rag import embedding_status
    emb_status = embedding_status()

    # GPU info (best-effort)
    gpu_info = {"available": False, "device_count": 0, "names": []}
    try:
        import torch
        gpu_info["available"] = torch.cuda.is_available()
        gpu_info["device_count"] = torch.cuda.device_count()
        if gpu_info["device_count"] > 0:
            gpu_info["names"] = [torch.cuda.get_device_name(i) for i in range(gpu_info["device_count"])]
    except Exception:
        pass

    status = {
        "status": "ok" if db_ok and emb_status.get("loaded", False) else "degraded",
        "db": {"ok": db_ok, "libraries": libs_count},
        "embedding": emb_status,
        "gpu": gpu_info,
    }
    return status


@app.get("/health/highlight", summary="Semantic highlight model health check")
async def health_highlight():
    """Return status of the semantic highlight model."""
    from mcp_server.semantic_highlight import highlight_status
    return highlight_status()

# --- API Models ---
class SearchRequest(BaseModel):
    library_name: str = Field(..., description="The name of the documentation library to search within (e.g., 'nextjs', 'fastapi').")
    search_term: str = Field(..., description="The query or term to search for.")
    limit: Optional[int] = Field(5, ge=1, le=20, description="The maximum number of results to return.")
    highlight: Optional[bool] = Field(False, description="Enable semantic highlighting to identify relevant sentences.")
    highlight_threshold: Optional[float] = Field(0.5, ge=0.0, le=1.0, description="Relevance threshold for highlighting (0-1). Lower = more sentences.")

class SearchResult(BaseModel):
    source: str
    content: str
    score: float
    highlighted: Optional[List[str]] = None
    highlight_scores: Optional[List[float]] = None

class ErrorResponse(BaseModel):
    error: str

# --- Admin models ---
class ResyncRequest(BaseModel):
    library_name: str
    rebuild_chunks: bool = True
    rebuild_file_index: bool = True
    recreate_indices: bool = True
    wait: bool = False

class ResyncResponse(BaseModel):
    started: bool
    result: Optional[dict] = None

class SyncFSRequest(BaseModel):
    fetch_descriptions: bool = True
    wait: bool = False

class AnalyzeRequest(BaseModel):
    library_name: str
    sample_query: str
    limit: Optional[int] = 100
    where_clause: Optional[str] = None

class AnalyzeResponse(BaseModel):
    explain: Optional[str]
    analyze: Optional[str]
    error: Optional[str]

# --- API Endpoints ---
@app.post(
    "/search",
    response_model=List[SearchResult],
    responses={404: {"model": ErrorResponse}, 500: {"model": ErrorResponse}},
    summary="Search a documentation library"
)
def search(request: SearchRequest):
    """
    Performs a semantic search within a specific library's documentation.
    
    Uses a **hybrid hybrid/reranking** approach:
    1. Retrieval: Finds top candidates using dense vector search (LanceDB).
    2. Reranking: Refines results using a CrossEncoder for high relevance.

    - **library_name**: Must match one of the directories in `llm-docs`.
    - **search_term**: The natural language query for the search.
    - **limit**: The number of top results to retrieve.

    The first time a library is queried, the server will index its documentation, which may cause a delay. Subsequent queries will be much faster.
    """
    from mcp_server.waf_rules import validate_request
    
    # Validate request through WAF
    validation = validate_request(request.library_name, request.search_term)
    if not validation.allowed:
        raise HTTPException(status_code=403, detail=validation.message)
    
    # Log any warnings
    if validation.warnings:
        logger.warning(f"WAF warnings for search: {validation.warnings}")
    
    try:
        results = search_library(
            request.library_name, 
            request.search_term, 
            request.limit,
            highlight=request.highlight,
            highlight_threshold=request.highlight_threshold
        )
        
        # Check if the search function returned an error message
        if results and "error" in results[0]:
            error_message = results[0]["error"]
            if "not found" in error_message:
                raise HTTPException(status_code=404, detail=error_message)
            else:
                raise HTTPException(status_code=500, detail=error_message)

        return results
    except HTTPException:
        raise
    except Exception as e:
        # Catch any other unexpected errors
        raise HTTPException(status_code=500, detail=f"An unexpected error occurred: {str(e)}")


# --- Library endpoints (metadata) ---
class Library(BaseModel):
    name: str
    llms_urls: List[str]
    docs_path: str
    description: Optional[str]


@app.get("/libraries", response_model=List[Library], summary="List available libraries")
async def list_all_libraries():
    """Return all libraries registered in the metadata DB."""
    return list_libraries()


@app.get("/libraries/{library_name}", response_model=Library, responses={404: {"model": ErrorResponse}})
async def get_library_endpoint(library_name: str):
    lib = get_library(library_name)
    if not lib:
        raise HTTPException(status_code=404, detail=f"Library not found: {library_name}")
    return lib


# --- MCP-specific endpoints ---
from fastapi.responses import PlainTextResponse

class MCPDocSearchRequest(BaseModel):
    library_name: str = Field(..., description="The library to search documentation for")
    query: str = Field(..., description="Natural language search query")
    limit: Optional[int] = Field(5, ge=1, le=20)
    highlight: Optional[bool] = Field(True, description="Enable semantic highlighting")
    
class MCPSkillDocRequest(BaseModel):
    platform: str = Field(..., description="Platform name (claude-code, antigravity, copilot, gemini-cli)")

class MCPSkillRepoRequest(BaseModel):
    query: str = Field(..., description="Search query for skills")
    platform: Optional[str] = Field(None, description="Filter by platform")
    limit: Optional[int] = Field(10, ge=1, le=50)


@app.get("/mcp/llms-txt/{library_name}", 
         response_class=PlainTextResponse,
         responses={404: {"model": ErrorResponse}},
         summary="Get llms.txt file for a library")
async def get_llms_txt(library_name: str):
    """
    Retrieve the llms.txt file for a specific library.
    
    Returns the raw llms.txt content if available for the library.
    This follows the llms.txt specification for library documentation.
    """
    from mcp_server.waf_rules import validate_request
    
    # Validate request
    validation = validate_request(library_name, "llms.txt")
    if not validation.allowed:
        raise HTTPException(status_code=403, detail=validation.message)
    
    try:
        lib = get_library(library_name)
        if not lib:
            raise HTTPException(status_code=404, detail=f"Library not found: {library_name}")
        
        docs_path = Path(lib.get("docs_path", ""))
        llms_txt_path = docs_path / "llms.txt"
        
        if not llms_txt_path.exists():
            raise HTTPException(status_code=404, detail=f"llms.txt not found for library: {library_name}")
        
        content = llms_txt_path.read_text(encoding="utf-8")
        return content
        
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error retrieving llms.txt for {library_name}: {e}")
        raise HTTPException(status_code=500, detail=f"Failed to retrieve llms.txt: {str(e)}")


@app.post("/mcp/search-docs",
          response_model=List[SearchResult],
          responses={403: {"model": ErrorResponse}, 404: {"model": ErrorResponse}},
          summary="MCP: Search documentation with semantic search")
async def mcp_search_documentation(request: MCPDocSearchRequest):
    """
    MCP endpoint for searching library documentation using semantic search.
    
    This endpoint is optimized for LLM agents using MCP to find relevant
    documentation based on natural language queries.
    
    - Uses semantic search with embeddings
    - Supports semantic highlighting to identify key sentences
    - Validates requests through WAF rules
    """
    from mcp_server.waf_rules import validate_request
    
    # Validate request
    validation = validate_request(request.library_name, request.query)
    if not validation.allowed:
        raise HTTPException(status_code=403, detail=validation.message)
    
    try:
        results = search_library(
            request.library_name,
            request.query,
            request.limit,
            highlight=request.highlight,
            highlight_threshold=0.5
        )
        
        if results and "error" in results[0]:
            error_message = results[0]["error"]
            if "not found" in error_message:
                raise HTTPException(status_code=404, detail=error_message)
            else:
                raise HTTPException(status_code=500, detail=error_message)
        
        return results
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"MCP doc search failed: {e}")
        raise HTTPException(status_code=500, detail=f"Search failed: {str(e)}")


@app.post("/mcp/skill-doc",
          response_class=PlainTextResponse,
          responses={404: {"model": ErrorResponse}},
          summary="MCP: Get skill documentation for a platform")
async def mcp_get_skill_doc(request: MCPSkillDocRequest):
    """
    Retrieve skill creation documentation for a specific coding agent platform.
    
    Returns the markdown documentation that explains how to create skills
    for the specified platform (claude-code, antigravity, copilot, gemini-cli).
    """
    from mcp_server.waf_rules import get_validator
    
    # Validate platform
    validator = get_validator()
    validation = validator.validate_platform(request.platform)
    if not validation.allowed:
        raise HTTPException(status_code=403, detail=validation.message)
    
    try:
        skills_docs_dir = Path(__file__).parent.parent / "skills-docs"
        doc_file = skills_docs_dir / f"{request.platform}.md"
        
        if not doc_file.exists():
            raise HTTPException(
                status_code=404, 
                detail=f"Skill documentation not found for platform: {request.platform}"
            )
        
        content = doc_file.read_text(encoding="utf-8")
        return content
        
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error retrieving skill doc for {request.platform}: {e}")
        raise HTTPException(status_code=500, detail=f"Failed to retrieve skill doc: {str(e)}")


@app.post("/mcp/search-skills",
          summary="MCP: Search skills from repositories")
async def mcp_search_skills(request: MCPSkillRepoRequest):
    """
    Search for skills in the skills repositories.
    
    This endpoint searches through the indexed skills from various
    repositories and returns relevant matches.
    """
    from mcp_server.waf_rules import get_validator
    
    # Validate query
    validator = get_validator()
    validation = validator.validate_search_query(request.query)
    if not validation.allowed:
        raise HTTPException(status_code=403, detail=validation.message)
    
    if request.platform:
        plat_validation = validator.validate_platform(request.platform)
        if not plat_validation.allowed:
            raise HTTPException(status_code=403, detail=plat_validation.message)
    
    try:
        # Use the existing skills router functionality
        from mcp_server.skills import get_indexer
        
        indexer = get_indexer()
        loop = asyncio.get_event_loop()
        
        results = await loop.run_in_executor(
            None,
            lambda: indexer.search(
                request.query,
                platform=request.platform,
                limit=request.limit,
                rerank=True
            )
        )
        
        # Convert to dict format for response
        return [
            {
                "name": r.name,
                "description": r.description,
                "platform": r.platform,
                "file_path": r.file_path,
                "score": r.score,
                "content_preview": r.content_preview,
                "folder_path": r.folder_path,
                "has_scripts": r.has_scripts,
                "has_examples": r.has_examples
            }
            for r in results
        ]
        
    except Exception as e:
        logger.error(f"MCP skill search failed: {e}")
        raise HTTPException(status_code=500, detail=f"Skill search failed: {str(e)}")


# --- Startup task: sync metadata DB ---
@app.on_event("startup")
async def startup_event():
    # Ensure DB exists and do a background sync to fetch descriptions from the web.
    ensure_db_initialized()
    loop = asyncio.get_event_loop()
    # Run the filesystem sync in a thread to avoid blocking startup
    loop.run_in_executor(None, sync_from_filesystem)


# --- Admin endpoints ---
@app.post("/admin/resync", response_model=ResyncResponse, summary="Rebuild library indexes")
async def admin_resync(req: ResyncRequest):
    """Trigger a rebuild of the LanceDB tables for a library.

    - If `wait` is true, the server will perform the action synchronously and
      return the results once complete. Otherwise it will run in a background
      thread and return immediately with `started: true`.
    """
    loop = asyncio.get_event_loop()
    if req.wait:
        try:
            # Use executor to avoid blocking even if wait=True requested
            res = await loop.run_in_executor(
                None, 
                rebuild_library, 
                req.library_name, 
                req.rebuild_chunks, 
                req.rebuild_file_index, 
                req.recreate_indices
            )
            return ResyncResponse(started=True, result=res)
        except Exception as e:
            raise HTTPException(status_code=500, detail=str(e))
    else:
        # run in executor and return quickly
        loop.run_in_executor(None, rebuild_library, req.library_name, req.rebuild_chunks, req.rebuild_file_index, req.recreate_indices)
        return ResyncResponse(started=True, result=None)


@app.post("/admin/sync_fs", summary="Sync metadata DB from filesystem (scan llm-docs)")
async def admin_sync_fs(req: SyncFSRequest):
    """Trigger a sync of the metadata DB from `llm-docs`.

    If `wait` is true, the call will block until sync finishes.
    """
    loop = asyncio.get_event_loop()
    if req.wait:
        try:
            await loop.run_in_executor(None, sync_from_filesystem, req.fetch_descriptions)
            return {"status": "ok"}
        except Exception as e:
            raise HTTPException(status_code=500, detail=str(e))
    else:
        loop.run_in_executor(None, sync_from_filesystem, req.fetch_descriptions)
        return {"started": True}


@app.post("/admin/analyze", response_model=AnalyzeResponse, summary="Analyze a sample query's plan for index tuning")
async def admin_analyze(req: AnalyzeRequest):
    """Run explain_plan and analyze_plan for a sample query to help tune indices.

    Returns textual explain/analyze outputs which can be inspected to decide on
    better ANN parameters or scalar indexes (see the local `lancedb-doc`).
    """
    try:
        loop = asyncio.get_event_loop()
        out = await loop.run_in_executor(
            None, 
            analyze_query, 
            req.library_name, 
            req.sample_query, 
            req.limit, 
            req.where_clause
        )
        if "error" in out:
            return AnalyzeResponse(explain=None, analyze=None, error=out.get("error"))
        return AnalyzeResponse(explain=out.get("explain"), analyze=out.get("analyze"), error=None)
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/admin/index-config", summary="Get current index tuning configuration")
async def admin_get_index_config():
    from mcp_server.index_config import get_config
    return get_config()


@app.post("/admin/index-config", summary="Update index tuning configuration")
async def admin_update_index_config(cfg: dict):
    """Patch index configuration. Example payload:
    {"ann_nlist": 64, "ann_nprobe": 8}
    """
    from mcp_server.index_config import update_config
    try:
        new = update_config(cfg)
        return new
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/admin/auto-tune", summary="Run automated tuning for a library")
async def admin_auto_tune(payload: dict):
    """Request payload example:
    {
      "library_name": "nextjs",
      "sample_queries": ["routing", "data fetching"],
      "param_grid": [{"ann_nlist":32},{"ann_nlist":64}],
      "persist": false,
      "wait": true
    }
    """
    from mcp_server.rag import tune_indices
    library = payload.get('library_name')
    sample_queries = payload.get('sample_queries', [])
    param_grid = payload.get('param_grid', [])
    persist = payload.get('persist', False)
    wait = payload.get('wait', True)

    if not library or not sample_queries or not param_grid:
        raise HTTPException(status_code=400, detail="library_name, sample_queries and param_grid are required")

    loop = asyncio.get_event_loop()
    if wait:
        try:
            out = await loop.run_in_executor(
                None, 
                tune_indices, 
                library, 
                sample_queries, 
                param_grid, 
                persist
            )
            return out
        except Exception as e:
            raise HTTPException(status_code=500, detail=str(e))
    else:
        loop.run_in_executor(None, tune_indices, library, sample_queries, param_grid, persist)
        return {"started": True}


# --- WAF Admin endpoints ---
@app.get("/admin/waf/rules", summary="List all WAF rules")
async def admin_list_waf_rules():
    """Get all configured WAF rules."""
    from mcp_server.waf_rules import get_validator
    
    validator = get_validator()
    rules = []
    
    for rule_id, rule in validator.rule_set.rules.items():
        rules.append({
            "rule_id": rule.rule_id,
            "rule_type": rule.rule_type.name,
            "action": rule.action.name,
            "target": rule.target,
            "pattern": rule.pattern,
            "priority": rule.priority,
            "enabled": rule.enabled,
            "description": rule.description
        })
    
    return {"rules": rules, "total": len(rules)}


@app.post("/admin/waf/rules/{rule_id}/enable", summary="Enable a WAF rule")
async def admin_enable_waf_rule(rule_id: str):
    """Enable a specific WAF rule."""
    from mcp_server.waf_rules import get_validator
    
    validator = get_validator()
    success = validator.rule_set.enable_rule(rule_id)
    
    if not success:
        raise HTTPException(status_code=404, detail=f"Rule not found: {rule_id}")
    
    return {"rule_id": rule_id, "enabled": True}


@app.post("/admin/waf/rules/{rule_id}/disable", summary="Disable a WAF rule")
async def admin_disable_waf_rule(rule_id: str):
    """Disable a specific WAF rule."""
    from mcp_server.waf_rules import get_validator
    
    validator = get_validator()
    success = validator.rule_set.disable_rule(rule_id)
    
    if not success:
        raise HTTPException(status_code=404, detail=f"Rule not found: {rule_id}")
    
    return {"rule_id": rule_id, "enabled": False}


@app.delete("/admin/waf/rules/{rule_id}", summary="Delete a WAF rule")
async def admin_delete_waf_rule(rule_id: str):
    """Remove a WAF rule."""
    from mcp_server.waf_rules import get_validator
    
    validator = get_validator()
    success = validator.rule_set.remove_rule(rule_id)
    
    if not success:
        raise HTTPException(status_code=404, detail=f"Rule not found: {rule_id}")
    
    return {"rule_id": rule_id, "deleted": True}


@app.post("/admin/waf/rules", summary="Add a new WAF rule")
async def admin_add_waf_rule(rule_data: dict):
    """
    Add a new WAF rule.
    
    Example payload:
    {
      "rule_id": "custom_rule_1",
      "rule_type": "PATTERN",
      "action": "DENY",
      "target": "query",
      "pattern": "bad_pattern",
      "priority": 50,
      "description": "Block bad patterns"
    }
    """
    from mcp_server.waf_rules import get_validator, WAFRule, RuleType, RuleAction
    
    try:
        rule = WAFRule(
            rule_id=rule_data["rule_id"],
            rule_type=RuleType[rule_data["rule_type"].upper()],
            action=RuleAction[rule_data["action"].upper()],
            target=rule_data["target"],
            pattern=rule_data.get("pattern"),
            priority=rule_data.get("priority", 100),
            enabled=rule_data.get("enabled", True),
            description=rule_data.get("description", "")
        )
        
        validator = get_validator()
        validator.rule_set.add_rule(rule)
        
        return {"rule_id": rule.rule_id, "added": True}
    
    except KeyError as e:
        raise HTTPException(status_code=400, detail=f"Missing required field: {e}")
    except ValueError as e:
        raise HTTPException(status_code=400, detail=f"Invalid value: {e}")
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/admin/waf/stats", summary="Get WAF statistics")
async def admin_waf_stats():
    """Get WAF request statistics."""
    from mcp_server.waf_rules import get_validator
    
    validator = get_validator()
    
    total_rules = len(validator.rule_set.rules)
    enabled_rules = sum(1 for r in validator.rule_set.rules.values() if r.enabled)
    
    rules_by_type = {}
    rules_by_action = {}
    
    for rule in validator.rule_set.rules.values():
        rule_type = rule.rule_type.name
        action = rule.action.name
        
        rules_by_type[rule_type] = rules_by_type.get(rule_type, 0) + 1
        rules_by_action[action] = rules_by_action.get(action, 0) + 1
    
    return {
        "total_rules": total_rules,
        "enabled_rules": enabled_rules,
        "disabled_rules": total_rules - enabled_rules,
        "rules_by_type": rules_by_type,
        "rules_by_action": rules_by_action,
        "recent_requests": len(validator.request_history)
    }


# --- Server Execution ---
if __name__ == "__main__":
    # This allows running the server directly for development
    # For production, it's better to use a process manager like Gunicorn or Uvicorn directly
    print("Starting MCP RAG Server...")
    print("To access the interactive API docs, visit http://0.0.0.0:8000/docs")
    uvicorn.run(app, host="0.0.0.0", port=8000)
