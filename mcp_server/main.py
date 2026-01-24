import uvicorn
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field
from typing import List, Optional
import asyncio

# It's good practice to use the absolute import path
# This assumes you run the server with `uvicorn mcp_server.main:app` from the project root
from mcp_server.rag import search_library, rebuild_library, analyze_query
from mcp_server.db import ensure_db_initialized, sync_from_filesystem, list_libraries, get_library

# --- FastAPI App Initialization ---
app = FastAPI(
    title="Podlab MCP RAG Server",
    description="A server providing Retrieval-Augmented Generation (RAG) capabilities over a curated set of documentation.",
    version="1.0.0",
    host="0.0.0.0",
    port="8000",
)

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

# --- API Models ---
class SearchRequest(BaseModel):
    library_name: str = Field(..., description="The name of the documentation library to search within (e.g., 'nextjs', 'fastapi').")
    search_term: str = Field(..., description="The query or term to search for.")
    limit: Optional[int] = Field(5, ge=1, le=20, description="The maximum number of results to return.")

class SearchResult(BaseModel):
    source: str
    content: str
    score: float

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
async def search(request: SearchRequest):
    """
    Performs a semantic search within a specific library's documentation.

    - **library_name**: Must match one of the directories in `llm-docs`.
    - **search_term**: The natural language query for the search.
    - **limit**: The number of top results to retrieve.

    The first time a library is queried, the server will index its documentation, which may cause a delay. Subsequent queries will be much faster.
    """
    try:
        results = search_library(request.library_name, request.search_term, request.limit)
        
        # Check if the search function returned an error message
        if results and "error" in results[0]:
            error_message = results[0]["error"]
            if "not found" in error_message:
                raise HTTPException(status_code=404, detail=error_message)
            else:
                raise HTTPException(status_code=500, detail=error_message)

        return results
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
            res = rebuild_library(req.library_name, req.rebuild_chunks, req.rebuild_file_index, req.recreate_indices)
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
            sync_from_filesystem(fetch_descriptions=req.fetch_descriptions)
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
        out = analyze_query(req.library_name, req.sample_query, req.limit, req.where_clause)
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
            out = tune_indices(library, sample_queries, param_grid, persist=persist)
            return out
        except Exception as e:
            raise HTTPException(status_code=500, detail=str(e))
    else:
        loop.run_in_executor(None, tune_indices, library, sample_queries, param_grid, persist)
        return {"started": True}

# --- Server Execution ---
if __name__ == "__main__":
    # This allows running the server directly for development
    # For production, it's better to use a process manager like Gunicorn or Uvicorn directly
    print("Starting MCP RAG Server...")
    print("To access the interactive API docs, visit http://0.0.0.0:8000/docs")
    uvicorn.run(app, host="0.0.0.0", port=8000)
