"""
Skills API router for FastAPI.

Provides REST endpoints for skill search, browsing, generation, and conversion.
"""

from __future__ import annotations

import asyncio
from typing import Any, List, Optional

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from mcp_server.logging_config import get_logger, log_exception
from mcp_server.cache import (
    get_cached_search,
    set_cached_search,
    get_cached_skill,
    set_cached_skill,
    get_cached_generated,
    set_cached_generated,
    invalidate_search_cache,
    get_cache_stats,
)
from mcp_server.skills import (
    Platform,
    get_indexer,
    get_generator,
    convert_skill,
    SkillSearchResult as IndexerSearchResult,
)

logger = get_logger(__name__)

# ═══════════════════════════════════════════════════════════════════════════════
# Router Setup
# ═══════════════════════════════════════════════════════════════════════════════

router = APIRouter(prefix="/skills", tags=["Skills"])


# ═══════════════════════════════════════════════════════════════════════════════
# Request/Response Models
# ═══════════════════════════════════════════════════════════════════════════════

class SkillSearchRequest(BaseModel):
    """Request model for semantic skill search."""
    query: str = Field(..., description="Search query for finding skills.", min_length=1, max_length=500)
    platform: Optional[str] = Field(None, description="Filter by platform (claude-code, antigravity, copilot, gemini-cli).")
    limit: int = Field(10, ge=1, le=50, description="Maximum number of results.")
    rerank: bool = Field(True, description="Apply reranking for better precision.")


class SkillSearchResult(BaseModel):
    """Search result for a skill."""
    name: str
    description: str
    platform: str
    file_path: str
    score: float
    content_preview: str
    folder_path: str
    has_scripts: bool = False
    has_examples: bool = False


class SkillDetail(BaseModel):
    """Detailed skill information."""
    name: str
    description: str
    platform: str
    file_path: str
    folder_path: str
    content_preview: str
    has_scripts: bool = False
    has_examples: bool = False
    has_references: bool = False
    full_content: Optional[str] = None


class SkillListItem(BaseModel):
    """Skill list item (without content)."""
    name: str
    description: str
    platform: str
    file_path: str
    has_scripts: bool = False
    has_examples: bool = False


class GenerateRequest(BaseModel):
    """Request model for skill generation."""
    description: str = Field(..., description="Description of what the skill should do.", min_length=10, max_length=2000)
    platform: str = Field("claude-code", description="Target platform.")
    example_skills: Optional[List[str]] = Field(None, description="Optional example skill contents for context.")


class GeneratedSkillResponse(BaseModel):
    """Response from skill generation."""
    success: bool
    name: str = ""
    description: str = ""
    content: str = ""
    platform: str = ""
    error: Optional[str] = None


class ConvertRequest(BaseModel):
    """Request model for skill conversion."""
    skill_content: str = Field(..., description="SKILL.md content to convert.", min_length=10)
    source_platform: str = Field(..., description="Source platform.")
    target_platform: str = Field(..., description="Target platform.")


class ValidateRequest(BaseModel):
    """Request model for skill validation."""
    skill_content: str = Field(..., description="SKILL.md content to validate.")
    platform: str = Field("claude-code", description="Target platform for validation.")


class ValidateResponse(BaseModel):
    """Response from skill validation."""
    valid: bool
    name: Optional[str] = None
    description: Optional[str] = None
    errors: List[str] = []
    warnings: List[str] = []


class PlatformInfo(BaseModel):
    """Platform information."""
    id: str
    name: str
    skill_locations: List[str]
    doc_file: Optional[str] = None


class SkillStatsResponse(BaseModel):
    """Statistics about indexed skills."""
    indexed: bool
    total_skills: int
    platforms: dict[str, int]


class ErrorResponse(BaseModel):
    """Error response."""
    error: str


# ═══════════════════════════════════════════════════════════════════════════════
# Platform Metadata
# ═══════════════════════════════════════════════════════════════════════════════

PLATFORMS = [
    PlatformInfo(
        id="claude-code",
        name="Claude Code",
        skill_locations=[".claude/skills/", "~/.claude/skills/"],
        doc_file="claude-code.md"
    ),
    PlatformInfo(
        id="antigravity",
        name="Antigravity (Google)",
        skill_locations=[".agent/skills/", "~/.gemini/antigravity/global_skills/"],
        doc_file="antigravity.md"
    ),
    PlatformInfo(
        id="copilot",
        name="GitHub Copilot",
        skill_locations=[".github/skills/", "~/.copilot/skills/"],
        doc_file="copilot.md"
    ),
    PlatformInfo(
        id="gemini-cli",
        name="Gemini CLI",
        skill_locations=[".gemini/skills/", "~/.gemini/skills/"],
        doc_file="gemini-cli.md"
    ),
]


# ═══════════════════════════════════════════════════════════════════════════════
# Search & Browse Endpoints
# ═══════════════════════════════════════════════════════════════════════════════

@router.post(
    "/search",
    response_model=List[SkillSearchResult],
    responses={500: {"model": ErrorResponse}},
    summary="Search skills",
    description="Semantic search over indexed skills with optional platform filtering and reranking."
)
async def search_skills_endpoint(request: SkillSearchRequest):
    """
    Perform semantic search over the skills repository.
    
    Returns skills ranked by relevance to the query. The search uses
    vector similarity with optional cross-encoder reranking for precision.
    """
    # Check cache first
    cached = get_cached_search(request.query, request.platform, request.limit)
    if cached.hit:
        logger.debug("Returning cached search results")
        return cached.data
    
    try:
        indexer = get_indexer()
        
        # Run search in thread pool to avoid blocking
        loop = asyncio.get_event_loop()
        results = await loop.run_in_executor(
            None,
            lambda: indexer.search(
                request.query,
                platform=request.platform,
                limit=request.limit,
                rerank=request.rerank
            )
        )
        
        # Convert to response models
        response_data = [
            SkillSearchResult(
                name=r.name,
                description=r.description,
                platform=r.platform,
                file_path=r.file_path,
                score=r.score,
                content_preview=r.content_preview,
                folder_path=r.folder_path,
                has_scripts=r.has_scripts,
                has_examples=r.has_examples,
            )
            for r in results
        ]
        
        # Cache results
        set_cached_search(
            request.query,
            request.platform,
            request.limit,
            [r.model_dump() for r in response_data]
        )
        
        return response_data
        
    except Exception as e:
        log_exception(logger, "Skill search failed", e, query=request.query[:50])
        raise HTTPException(status_code=500, detail=f"Search failed: {str(e)}")


@router.get(
    "",
    response_model=List[SkillListItem],
    summary="List skills",
    description="List indexed skills with optional filtering."
)
async def list_skills_endpoint(
    platform: Optional[str] = Query(None, description="Filter by platform"),
    limit: int = Query(100, ge=1, le=1000),
    offset: int = Query(0, ge=0)
):
    """List all indexed skills with optional filtering by platform."""
    try:
        indexer = get_indexer()
        
        loop = asyncio.get_event_loop()
        skills = await loop.run_in_executor(
            None,
            lambda: indexer.list_skills(platform=platform, limit=limit, offset=offset)
        )
        
        return [
            SkillListItem(
                name=s.get("name", ""),
                description=s.get("description", ""),
                platform=s.get("platform", ""),
                file_path=s.get("file_path", ""),
                has_scripts=s.get("has_scripts", False),
                has_examples=s.get("has_examples", False),
            )
            for s in skills
        ]
        
    except Exception as e:
        log_exception(logger, "Failed to list skills", e)
        raise HTTPException(status_code=500, detail=f"Failed to list skills: {str(e)}")


@router.get(
    "/platforms",
    response_model=List[PlatformInfo],
    summary="List platforms",
    description="List supported AI coding platforms."
)
async def list_platforms():
    """Return information about supported platforms."""
    return PLATFORMS


@router.get(
    "/{skill_name}",
    response_model=SkillDetail,
    responses={404: {"model": ErrorResponse}},
    summary="Get skill details",
    description="Get detailed information about a specific skill."
)
async def get_skill_endpoint(
    skill_name: str,
    platform: Optional[str] = Query(None, description="Filter by platform"),
    include_content: bool = Query(False, description="Include full skill content")
):
    """Get details for a specific skill by name."""
    # Check cache
    cached = get_cached_skill(skill_name, platform)
    if cached.hit and not include_content:
        return cached.data
    
    try:
        indexer = get_indexer()
        
        loop = asyncio.get_event_loop()
        skill = await loop.run_in_executor(
            None,
            lambda: indexer.get_skill(skill_name, platform)
        )
        
        if not skill:
            raise HTTPException(status_code=404, detail=f"Skill not found: {skill_name}")
        
        # Load full content if requested
        full_content = None
        if include_content:
            try:
                from pathlib import Path
                file_path = Path(skill.get("file_path", ""))
                if file_path.exists():
                    full_content = file_path.read_text(encoding="utf-8")
            except Exception as e:
                logger.warning(f"Could not load skill content: {e}")
        
        response = SkillDetail(
            name=skill.get("name", ""),
            description=skill.get("description", ""),
            platform=skill.get("platform", ""),
            file_path=skill.get("file_path", ""),
            folder_path=skill.get("folder_path", ""),
            content_preview=skill.get("content_preview", ""),
            has_scripts=skill.get("has_scripts", False),
            has_examples=skill.get("has_examples", False),
            has_references=skill.get("has_references", False),
            full_content=full_content,
        )
        
        # Cache (without full content)
        if not include_content:
            set_cached_skill(skill_name, platform, response.model_dump())
        
        return response
        
    except HTTPException:
        raise
    except Exception as e:
        log_exception(logger, "Failed to get skill", e, name=skill_name)
        raise HTTPException(status_code=500, detail=f"Failed to get skill: {str(e)}")


# ═══════════════════════════════════════════════════════════════════════════════
# Generation Endpoints
# ═══════════════════════════════════════════════════════════════════════════════

@router.post(
    "/generate",
    response_model=GeneratedSkillResponse,
    responses={500: {"model": ErrorResponse}, 503: {"model": ErrorResponse}},
    summary="Generate skill",
    description="Generate a new skill using AI based on a description."
)
async def generate_skill_endpoint(request: GenerateRequest):
    """
    Generate a new skill using Ollama LLM.
    
    Requires Ollama to be running with the configured model.
    The generated skill is validated and returned as SKILL.md content.
    """
    # Check cache for identical requests
    cached = get_cached_generated(request.description, request.platform)
    if cached.hit:
        logger.debug("Returning cached generated skill")
        return GeneratedSkillResponse(**cached.data)
    
    try:
        generator = get_generator()
        
        # Check if generator is available
        if not generator.is_available():
            raise HTTPException(
                status_code=503,
                detail="Skill generation unavailable: Ollama not running or model not loaded"
            )
        
        # Generate skill
        result = await generator.generate(
            request.description,
            platform=request.platform,
            example_skills=request.example_skills
        )
        
        response = GeneratedSkillResponse(
            success=result.success,
            name=result.name,
            description=result.description,
            content=result.content,
            platform=result.platform,
            error=result.error
        )
        
        # Cache successful generations
        if result.success:
            set_cached_generated(
                request.description,
                request.platform,
                response.model_dump()
            )
        
        return response
        
    except HTTPException:
        raise
    except Exception as e:
        log_exception(logger, "Skill generation failed", e)
        raise HTTPException(status_code=500, detail=f"Generation failed: {str(e)}")


@router.post(
    "/convert",
    response_model=GeneratedSkillResponse,
    responses={500: {"model": ErrorResponse}, 503: {"model": ErrorResponse}},
    summary="Convert skill",
    description="Convert a skill from one platform to another."
)
async def convert_skill_endpoint(request: ConvertRequest):
    """
    Convert a skill between platforms.
    
    Adapts the skill's frontmatter and content to match the target
    platform's conventions.
    """
    try:
        result = await convert_skill(
            request.skill_content,
            source_platform=request.source_platform,
            target_platform=request.target_platform
        )
        
        return GeneratedSkillResponse(
            success=result.success,
            name=result.name,
            description=result.description,
            content=result.content,
            platform=result.platform,
            error=result.error
        )
        
    except Exception as e:
        log_exception(logger, "Skill conversion failed", e)
        raise HTTPException(status_code=500, detail=f"Conversion failed: {str(e)}")


@router.post(
    "/validate",
    response_model=ValidateResponse,
    summary="Validate skill",
    description="Validate skill content against platform specifications."
)
async def validate_skill_endpoint(request: ValidateRequest):
    """
    Validate a skill's content and structure.
    
    Checks frontmatter fields, required elements, and platform-specific
    requirements.
    """
    from mcp_server.skills import SkillParser, SkillParseError, Platform
    
    errors = []
    warnings = []
    
    try:
        # Parse platform
        try:
            platform = Platform(request.platform.lower())
        except ValueError:
            platform = Platform.CLAUDE_CODE
            warnings.append(f"Unknown platform '{request.platform}', validating as claude-code")
        
        # Parse skill
        parser = SkillParser()
        skill = parser.parse_content(request.skill_content, platform=platform)
        
        # Check name
        if not skill.name:
            errors.append("Missing skill name")
        elif len(skill.name) > 64:
            errors.append("Skill name exceeds 64 characters")
        
        # Check description
        if not skill.description:
            warnings.append("No description provided - skill may not be discovered by AI")
        elif len(skill.description) > 1024:
            warnings.append("Description exceeds 1024 characters - may be truncated")
        
        # Check content
        if len(skill.content) < 50:
            warnings.append("Skill content is very short - consider adding more detail")
        
        return ValidateResponse(
            valid=len(errors) == 0,
            name=skill.name,
            description=skill.description[:200] if skill.description else None,
            errors=errors,
            warnings=warnings
        )
        
    except SkillParseError as e:
        return ValidateResponse(
            valid=False,
            errors=[f"Parse error: {str(e)}"],
            warnings=warnings
        )
    except Exception as e:
        return ValidateResponse(
            valid=False,
            errors=[f"Validation error: {str(e)}"],
            warnings=warnings
        )


# ═══════════════════════════════════════════════════════════════════════════════
# Admin Endpoints
# ═══════════════════════════════════════════════════════════════════════════════

@router.get(
    "/admin/stats",
    response_model=SkillStatsResponse,
    summary="Get indexing stats",
    description="Get statistics about indexed skills."
)
async def get_stats_endpoint():
    """Return statistics about the skills index."""
    try:
        indexer = get_indexer()
        stats = indexer.get_stats()
        
        return SkillStatsResponse(
            indexed=stats.get("indexed", False),
            total_skills=stats.get("total_skills", 0),
            platforms=stats.get("platforms", {})
        )
    except Exception as e:
        log_exception(logger, "Failed to get stats", e)
        raise HTTPException(status_code=500, detail=str(e))


@router.post(
    "/admin/reindex",
    summary="Rebuild skills index",
    description="Rebuild the skills search index."
)
async def reindex_endpoint(
    force: bool = Query(True, description="Force rebuild even if index exists"),
    wait: bool = Query(False, description="Wait for completion")
):
    """Trigger a rebuild of the skills index."""
    try:
        indexer = get_indexer()
        
        if wait:
            loop = asyncio.get_event_loop()
            stats = await loop.run_in_executor(
                None,
                lambda: indexer.build_index(force_rebuild=force)
            )
            
            # Invalidate search cache
            invalidate_search_cache()
            
            return {
                "success": True,
                "stats": {
                    "total": stats.total_skills,
                    "indexed": stats.indexed_skills,
                    "failed": stats.failed_skills,
                    "duration_seconds": stats.duration_seconds,
                    "platforms": stats.platforms
                }
            }
        else:
            # Start in background
            loop = asyncio.get_event_loop()
            loop.run_in_executor(
                None,
                lambda: indexer.build_index(force_rebuild=force)
            )
            
            return {"started": True}
            
    except Exception as e:
        log_exception(logger, "Reindex failed", e)
        raise HTTPException(status_code=500, detail=str(e))


@router.get(
    "/admin/cache",
    summary="Get cache stats",
    description="Get Redis cache statistics."
)
async def get_cache_stats_endpoint():
    """Return cache statistics."""
    return get_cache_stats()


@router.post(
    "/admin/cache/clear",
    summary="Clear cache",
    description="Clear the skills cache."
)
async def clear_cache_endpoint():
    """Clear all cached skill data."""
    try:
        deleted = invalidate_search_cache()
        return {"cleared": True, "keys_deleted": deleted}
    except Exception as e:
        log_exception(logger, "Cache clear failed", e)
        raise HTTPException(status_code=500, detail=str(e))
