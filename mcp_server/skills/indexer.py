"""
Skill indexer for building and searching LanceDB vector indexes.

Provides optimized semantic search over the skills repository with
file-level and chunk-level indexing for efficient retrieval.
"""

from __future__ import annotations

import hashlib
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Iterator, Optional, Sequence

import lancedb
import pyarrow as pa
from sentence_transformers import SentenceTransformer, CrossEncoder

from mcp_server.logging_config import get_logger, log_exception
from mcp_server.skills.parser import (
    Platform,
    Skill,
    SkillParser,
    SkillParseError,
)

logger = get_logger(__name__)


# ═══════════════════════════════════════════════════════════════════════════════
# Configuration
# ═══════════════════════════════════════════════════════════════════════════════

SKILLS_REPOS_DIR = Path(__file__).parent.parent.parent / "skills-repos"
SKILLS_DOCS_DIR = Path(__file__).parent.parent.parent / "skills-docs"
VECTOR_STORE_DIR = Path(__file__).parent.parent / ".vector_store"

# Table names
SKILLS_TABLE = "skills_index"
SKILLS_DOCS_TABLE = "skills_docs_index"

# Embedding model (same as used for library docs for consistency)
EMBEDDING_MODEL = "all-MiniLM-L6-v2"
RERANK_MODEL = "cross-encoder/ms-marco-MiniLM-L-6-v2"

# Indexing configuration
MAX_WORKERS = 4
BATCH_SIZE = 100
CHUNK_SIZE = 800
CHUNK_OVERLAP = 100


# ═══════════════════════════════════════════════════════════════════════════════
# Result Types
# ═══════════════════════════════════════════════════════════════════════════════

@dataclass(slots=True)
class SkillSearchResult:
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


@dataclass(slots=True)
class IndexingStats:
    """Statistics from an indexing operation."""
    total_skills: int = 0
    indexed_skills: int = 0
    failed_skills: int = 0
    duration_seconds: float = 0.0
    platforms: dict[str, int] = None  # type: ignore
    
    def __post_init__(self):
        if self.platforms is None:
            self.platforms = {}


# ═══════════════════════════════════════════════════════════════════════════════
# Model Management (Singletons)
# ═══════════════════════════════════════════════════════════════════════════════

_embedding_model: Optional[SentenceTransformer] = None
_reranker: Optional[CrossEncoder] = None
_db_connection: Optional[lancedb.DBConnection] = None


def _get_device() -> str:
    """Detect best available device for inference."""
    try:
        import torch
        if torch.cuda.is_available():
            device_name = torch.cuda.get_device_name(0)
            logger.info(f"Using CUDA device: {device_name}")
            return "cuda"
    except ImportError:
        pass
    except Exception as e:
        logger.warning(f"CUDA check failed: {e}")
    
    logger.info("Using CPU for inference")
    return "cpu"


def get_embedding_model() -> SentenceTransformer:
    """Get or initialize the embedding model singleton."""
    global _embedding_model
    if _embedding_model is None:
        device = _get_device()
        logger.info(f"Loading embedding model '{EMBEDDING_MODEL}'")
        _embedding_model = SentenceTransformer(EMBEDDING_MODEL, device=device)
    return _embedding_model


def get_reranker() -> CrossEncoder:
    """Get or initialize the reranker singleton."""
    global _reranker
    if _reranker is None:
        device = _get_device()
        logger.info(f"Loading reranker '{RERANK_MODEL}'")
        _reranker = CrossEncoder(RERANK_MODEL, device=device)
    return _reranker


def get_db_connection() -> lancedb.DBConnection:
    """Get or initialize the LanceDB connection singleton."""
    global _db_connection
    if _db_connection is None:
        VECTOR_STORE_DIR.mkdir(exist_ok=True)
        _db_connection = lancedb.connect(VECTOR_STORE_DIR)
        logger.info(f"Connected to LanceDB at {VECTOR_STORE_DIR}")
    return _db_connection


# ═══════════════════════════════════════════════════════════════════════════════
# Skill Discovery
# ═══════════════════════════════════════════════════════════════════════════════

def discover_skill_files(
    base_dir: Path,
    *,
    max_depth: int = 5
) -> Iterator[Path]:
    """
    Recursively discover SKILL.md files in a directory.
    
    Args:
        base_dir: Root directory to search.
        max_depth: Maximum directory depth to search.
        
    Yields:
        Paths to discovered SKILL.md files.
    """
    if not base_dir.exists():
        logger.warning(f"Skills directory does not exist: {base_dir}")
        return
    
    def _search(path: Path, depth: int) -> Iterator[Path]:
        if depth > max_depth:
            return
        
        try:
            for child in path.iterdir():
                if child.is_file() and child.name.lower() == "skill.md":
                    yield child
                elif child.is_dir() and not child.name.startswith("."):
                    yield from _search(child, depth + 1)
        except PermissionError:
            logger.warning(f"Permission denied accessing: {path}")
        except Exception as e:
            logger.warning(f"Error scanning {path}: {e}")
    
    yield from _search(base_dir, 0)


def count_skill_files(base_dir: Path) -> int:
    """Count skill files without fully scanning."""
    return sum(1 for _ in discover_skill_files(base_dir))


# ═══════════════════════════════════════════════════════════════════════════════
# Skill Indexer
# ═══════════════════════════════════════════════════════════════════════════════

class SkillIndexer:
    """
    Builds and manages LanceDB indexes for skills.
    
    Provides both full-text semantic search and metadata-based filtering.
    Uses file-level embeddings for initial retrieval and reranking for
    precision.
    
    Example:
        >>> indexer = SkillIndexer()
        >>> stats = indexer.build_index()
        >>> results = indexer.search("code review", platform="claude-code", limit=5)
    """
    
    def __init__(
        self,
        skills_repos_dir: Optional[Path] = None,
        skills_docs_dir: Optional[Path] = None,
        vector_store_dir: Optional[Path] = None
    ):
        """
        Initialize the indexer.
        
        Args:
            skills_repos_dir: Directory containing skill repositories.
            skills_docs_dir: Directory containing platform documentation.
            vector_store_dir: Directory for LanceDB storage.
        """
        self.skills_repos_dir = skills_repos_dir or SKILLS_REPOS_DIR
        self.skills_docs_dir = skills_docs_dir or SKILLS_DOCS_DIR
        self.vector_store_dir = vector_store_dir or VECTOR_STORE_DIR
        
        self._parser = SkillParser()
        self._model: Optional[SentenceTransformer] = None
        self._db: Optional[lancedb.DBConnection] = None
        
        logger.info(
            "SkillIndexer initialized",
            extra={
                "skills_repos_dir": str(self.skills_repos_dir),
                "skills_docs_dir": str(self.skills_docs_dir)
            }
        )
    
    @property
    def model(self) -> SentenceTransformer:
        """Lazy-load embedding model."""
        if self._model is None:
            self._model = get_embedding_model()
        return self._model
    
    @property
    def db(self) -> lancedb.DBConnection:
        """Lazy-load database connection."""
        if self._db is None:
            self.vector_store_dir.mkdir(exist_ok=True)
            self._db = lancedb.connect(self.vector_store_dir)
        return self._db
    
    def build_index(
        self,
        *,
        force_rebuild: bool = False,
        progress_callback: Optional[Callable[[int, int], None]] = None
    ) -> IndexingStats:
        """
        Build or rebuild the skills index.
        
        Args:
            force_rebuild: If True, drop existing index and rebuild.
            progress_callback: Optional callback(current, total) for progress.
            
        Returns:
            Indexing statistics.
        """
        start_time = time.perf_counter()
        stats = IndexingStats()
        
        logger.info("Starting skills indexing", extra={"force_rebuild": force_rebuild})
        
        # Drop existing table if rebuilding
        if force_rebuild and SKILLS_TABLE in self.db.table_names():
            logger.info(f"Dropping existing table: {SKILLS_TABLE}")
            self.db.drop_table(SKILLS_TABLE)
        
        # Check if table already exists
        if SKILLS_TABLE in self.db.table_names() and not force_rebuild:
            logger.info("Skills index already exists, skipping build")
            table = self.db.open_table(SKILLS_TABLE)
            stats.indexed_skills = len(table)
            return stats
        
        # Discover all skill files
        skill_files = list(discover_skill_files(self.skills_repos_dir))
        stats.total_skills = len(skill_files)
        
        logger.info(f"Discovered {stats.total_skills} skill files")
        
        if not skill_files:
            logger.warning("No skill files found to index")
            return stats
        
        # Parse skills in parallel
        skills: list[Skill] = []
        failed_paths: list[Path] = []
        
        with ThreadPoolExecutor(max_workers=MAX_WORKERS) as executor:
            future_to_path = {
                executor.submit(self._safe_parse, path): path
                for path in skill_files
            }
            
            for i, future in enumerate(as_completed(future_to_path)):
                path = future_to_path[future]
                
                try:
                    skill = future.result()
                    if skill is not None:
                        skills.append(skill)
                        
                        # Track platform counts
                        platform = skill.platform.value
                        stats.platforms[platform] = stats.platforms.get(platform, 0) + 1
                    else:
                        failed_paths.append(path)
                        
                except Exception as e:
                    log_exception(logger, "Failed to parse skill", e, path=str(path))
                    failed_paths.append(path)
                
                if progress_callback:
                    progress_callback(i + 1, stats.total_skills)
        
        stats.failed_skills = len(failed_paths)
        
        if failed_paths:
            logger.warning(
                f"Failed to parse {len(failed_paths)} skills",
                extra={"sample_failures": [str(p) for p in failed_paths[:5]]}
            )
        
        if not skills:
            logger.error("No skills successfully parsed")
            return stats
        
        # Create embeddings
        logger.info(f"Creating embeddings for {len(skills)} skills")
        
        # Use description + first 500 chars of content for embedding
        texts_for_embedding = [
            f"{s.name}: {s.description}\n{s.content[:500]}"
            for s in skills
        ]
        
        embeddings = self.model.encode(
            texts_for_embedding,
            show_progress_bar=True,
            batch_size=BATCH_SIZE
        )
        
        # Prepare data for LanceDB
        embedding_dim = self.model.get_sentence_embedding_dimension()
        
        schema = pa.schema([
            pa.field("vector", pa.list_(pa.float32(), list_size=embedding_dim)),
            pa.field("name", pa.string()),
            pa.field("description", pa.string()),
            pa.field("content_preview", pa.string()),  # First 1000 chars
            pa.field("platform", pa.string()),
            pa.field("file_path", pa.string()),
            pa.field("folder_path", pa.string()),
            pa.field("has_scripts", pa.bool_()),
            pa.field("has_examples", pa.bool_()),
            pa.field("has_references", pa.bool_()),
            pa.field("content_hash", pa.string()),
            pa.field("indexed_at", pa.string()),
        ])
        
        now = datetime.utcnow().isoformat() + "Z"
        
        data = [
            {
                "vector": emb.tolist(),
                "name": skill.name,
                "description": skill.description[:1024],  # Limit description length
                "content_preview": skill.content[:1000],
                "platform": skill.platform.value,
                "file_path": str(skill.file_path),
                "folder_path": str(skill.folder_path),
                "has_scripts": skill.folder_info.has_scripts,
                "has_examples": skill.folder_info.has_examples,
                "has_references": skill.folder_info.has_references,
                "content_hash": skill.content_hash,
                "indexed_at": now,
            }
            for skill, emb in zip(skills, embeddings)
        ]
        
        # Create table
        logger.info(f"Creating LanceDB table '{SKILLS_TABLE}'")
        table = self.db.create_table(SKILLS_TABLE, data=data, schema=schema)
        
        # Create indexes
        self._create_indexes(table)
        
        stats.indexed_skills = len(skills)
        stats.duration_seconds = time.perf_counter() - start_time
        
        logger.info(
            "Skills indexing complete",
            extra={
                "indexed": stats.indexed_skills,
                "failed": stats.failed_skills,
                "duration_seconds": f"{stats.duration_seconds:.2f}",
                "platforms": stats.platforms
            }
        )
        
        return stats
    
    def _safe_parse(self, path: Path) -> Optional[Skill]:
        """Parse skill with error handling."""
        try:
            return self._parser.parse_file(path)
        except SkillParseError as e:
            logger.debug(f"Parse error for {path}: {e}")
            return None
        except Exception as e:
            logger.debug(f"Unexpected error parsing {path}: {e}")
            return None
    
    def _create_indexes(self, table) -> None:
        """Create indexes for efficient querying."""
        try:
            table.create_index("platform")
            logger.debug("Created index on 'platform'")
        except Exception as e:
            logger.warning(f"Could not create platform index: {e}")
        
        try:
            table.create_index("vector", index_type="ivf_pq", nlist=64)
            logger.debug("Created ANN index on 'vector'")
        except Exception as e:
            logger.warning(f"Could not create vector index: {e}")
    
    def search(
        self,
        query: str,
        *,
        platform: Optional[str] = None,
        limit: int = 10,
        rerank: bool = True
    ) -> list[SkillSearchResult]:
        """
        Search for skills by semantic similarity.
        
        Args:
            query: Search query string.
            platform: Optional platform filter (claude-code, antigravity, etc.).
            limit: Maximum number of results.
            rerank: Whether to apply reranking for better precision.
            
        Returns:
            List of search results sorted by relevance.
        """
        if not query or not query.strip():
            logger.warning("Empty search query")
            return []
        
        # Ensure index exists
        if SKILLS_TABLE not in self.db.table_names():
            logger.warning("Skills index not found, building...")
            self.build_index()
            
            if SKILLS_TABLE not in self.db.table_names():
                logger.error("Failed to build skills index")
                return []
        
        table = self.db.open_table(SKILLS_TABLE)
        
        # Embed query
        query_vector = self.model.encode(query)
        
        # Build search
        search = table.search(query_vector)
        
        # Apply platform filter
        if platform:
            platform_normalized = platform.lower().strip()
            search = search.where(f"platform = '{platform_normalized}'")
        
        # Get more candidates for reranking
        candidate_limit = limit * 3 if rerank else limit
        
        try:
            results = search.limit(candidate_limit).to_list()
        except Exception as e:
            log_exception(logger, "Search query failed", e, query=query)
            return []
        
        if not results:
            logger.debug(f"No results for query: {query[:50]}...")
            return []
        
        # Apply reranking
        if rerank and len(results) > 1:
            results = self._rerank_results(query, results, limit)
        else:
            results = results[:limit]
        
        # Convert to result objects
        return [
            SkillSearchResult(
                name=r.get("name", ""),
                description=r.get("description", ""),
                platform=r.get("platform", ""),
                file_path=r.get("file_path", ""),
                score=r.get("_rerank_score", r.get("_distance", 0.0)),
                content_preview=r.get("content_preview", ""),
                folder_path=r.get("folder_path", ""),
                has_scripts=r.get("has_scripts", False),
                has_examples=r.get("has_examples", False),
            )
            for r in results
        ]
    
    def _rerank_results(
        self,
        query: str,
        results: list[dict],
        limit: int
    ) -> list[dict]:
        """Apply cross-encoder reranking for better precision."""
        try:
            reranker = get_reranker()
            
            # Create query-document pairs
            pairs = [
                [query, f"{r.get('name', '')}: {r.get('description', '')}"]
                for r in results
            ]
            
            scores = reranker.predict(pairs)
            
            # Attach scores and sort
            for r, score in zip(results, scores):
                r["_rerank_score"] = float(score)
            
            results = sorted(results, key=lambda x: x["_rerank_score"], reverse=True)
            
            return results[:limit]
            
        except Exception as e:
            log_exception(logger, "Reranking failed", e, include_traceback=False)
            return results[:limit]
    
    def list_skills(
        self,
        *,
        platform: Optional[str] = None,
        limit: int = 100,
        offset: int = 0
    ) -> list[dict[str, Any]]:
        """
        List indexed skills with optional filtering.
        
        Args:
            platform: Optional platform filter.
            limit: Maximum number of results.
            offset: Number of results to skip.
            
        Returns:
            List of skill metadata dicts.
        """
        if SKILLS_TABLE not in self.db.table_names():
            return []
        
        table = self.db.open_table(SKILLS_TABLE)
        
        # Build query
        query = table.search(None)  # No vector search, just filtering
        
        if platform:
            query = query.where(f"platform = '{platform.lower().strip()}'")
        
        try:
            # Note: LanceDB doesn't have native offset, so we fetch more and slice
            results = query.limit(limit + offset).to_list()
            return [
                {
                    "name": r.get("name"),
                    "description": r.get("description"),
                    "platform": r.get("platform"),
                    "file_path": r.get("file_path"),
                    "has_scripts": r.get("has_scripts"),
                    "has_examples": r.get("has_examples"),
                }
                for r in results[offset:]
            ]
        except Exception as e:
            log_exception(logger, "Failed to list skills", e)
            return []
    
    def get_skill(self, name: str, platform: Optional[str] = None) -> Optional[dict[str, Any]]:
        """
        Get a specific skill by name.
        
        Args:
            name: Skill name to look up.
            platform: Optional platform filter.
            
        Returns:
            Skill metadata dict or None if not found.
        """
        if SKILLS_TABLE not in self.db.table_names():
            return None
        
        table = self.db.open_table(SKILLS_TABLE)
        
        # Build where clause
        name_escaped = name.replace("'", "''")
        where = f"name = '{name_escaped}'"
        
        if platform:
            platform_escaped = platform.lower().strip().replace("'", "''")
            where += f" AND platform = '{platform_escaped}'"
        
        try:
            results = table.search(None).where(where).limit(1).to_list()
            
            if not results:
                return None
            
            r = results[0]
            return {
                "name": r.get("name"),
                "description": r.get("description"),
                "platform": r.get("platform"),
                "file_path": r.get("file_path"),
                "folder_path": r.get("folder_path"),
                "content_preview": r.get("content_preview"),
                "has_scripts": r.get("has_scripts"),
                "has_examples": r.get("has_examples"),
                "has_references": r.get("has_references"),
            }
        except Exception as e:
            log_exception(logger, "Failed to get skill", e, name=name)
            return None
    
    def get_stats(self) -> dict[str, Any]:
        """Get indexing statistics."""
        if SKILLS_TABLE not in self.db.table_names():
            return {
                "indexed": False,
                "total_skills": 0,
                "platforms": {},
            }
        
        table = self.db.open_table(SKILLS_TABLE)
        
        try:
            all_rows = table.search(None).limit(10000).to_list()
            
            platform_counts = {}
            for row in all_rows:
                p = row.get("platform", "unknown")
                platform_counts[p] = platform_counts.get(p, 0) + 1
            
            return {
                "indexed": True,
                "total_skills": len(all_rows),
                "platforms": platform_counts,
            }
        except Exception as e:
            log_exception(logger, "Failed to get stats", e)
            return {"indexed": True, "error": str(e)}


# ═══════════════════════════════════════════════════════════════════════════════
# Module-level Convenience
# ═══════════════════════════════════════════════════════════════════════════════

_default_indexer: Optional[SkillIndexer] = None


def get_indexer() -> SkillIndexer:
    """Get or create the default indexer instance."""
    global _default_indexer
    if _default_indexer is None:
        _default_indexer = SkillIndexer()
    return _default_indexer


def search_skills(query: str, **kwargs) -> list[SkillSearchResult]:
    """Convenience function to search skills."""
    return get_indexer().search(query, **kwargs)
