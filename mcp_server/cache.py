"""
Redis caching layer for skill search and generation results.

Provides transparent caching with automatic TTL, graceful degradation
when Redis is unavailable, and cache invalidation support.
"""

from __future__ import annotations

import hashlib
import json
import os
from contextlib import contextmanager
from dataclasses import dataclass
from functools import wraps
from typing import Any, Callable, Optional, TypeVar, ParamSpec

from mcp_server.logging_config import get_logger, log_exception

logger = get_logger(__name__)


# ═══════════════════════════════════════════════════════════════════════════════
# Configuration
# ═══════════════════════════════════════════════════════════════════════════════

REDIS_URL: str = os.getenv("REDIS_URL", "redis://localhost:6379/0")
REDIS_PREFIX: str = os.getenv("REDIS_PREFIX", "mcp:skills:")
REDIS_ENABLED: bool = os.getenv("REDIS_ENABLED", "true").lower() == "true"

# TTL values in seconds
TTL_SEARCH: int = int(os.getenv("CACHE_TTL_SEARCH", 3600))  # 1 hour
TTL_GENERATED: int = int(os.getenv("CACHE_TTL_GENERATED", 86400))  # 24 hours
TTL_SKILL: int = int(os.getenv("CACHE_TTL_SKILL", 1800))  # 30 minutes


# ═══════════════════════════════════════════════════════════════════════════════
# Redis Connection Management
# ═══════════════════════════════════════════════════════════════════════════════

_redis_client = None
_redis_available: Optional[bool] = None


def _get_redis():
    """Get or create Redis client with lazy import and connection."""
    global _redis_client, _redis_available
    
    if not REDIS_ENABLED:
        _redis_available = False
        return None
    
    if _redis_available is False:
        return None
    
    if _redis_client is not None:
        return _redis_client
    
    try:
        import redis
        
        _redis_client = redis.from_url(
            REDIS_URL,
            socket_timeout=2.0,
            socket_connect_timeout=2.0,
            retry_on_timeout=False,
            decode_responses=True
        )
        
        # Test connection
        _redis_client.ping()
        _redis_available = True
        logger.info("Redis connection established", extra={"url": REDIS_URL.split("@")[-1]})
        
        return _redis_client
        
    except ImportError:
        logger.warning("redis package not installed, caching disabled")
        _redis_available = False
        return None
    except Exception as e:
        log_exception(
            logger, "Redis connection failed, caching disabled", e,
            include_traceback=False
        )
        _redis_available = False
        return None


def is_cache_available() -> bool:
    """Check if caching is available."""
    if not REDIS_ENABLED:
        return False
    
    client = _get_redis()
    if client is None:
        return False
    
    try:
        client.ping()
        return True
    except Exception:
        return False


def reset_connection() -> None:
    """Reset Redis connection (e.g., after config change)."""
    global _redis_client, _redis_available
    
    if _redis_client is not None:
        try:
            _redis_client.close()
        except Exception:
            pass
    
    _redis_client = None
    _redis_available = None
    logger.debug("Redis connection reset")


# ═══════════════════════════════════════════════════════════════════════════════
# Cache Key Generation
# ═══════════════════════════════════════════════════════════════════════════════

def _make_key(namespace: str, *parts: Any) -> str:
    """
    Generate a cache key from namespace and parts.
    
    Args:
        namespace: Key namespace (e.g., "search", "skill", "generated").
        *parts: Variable parts to hash for the key.
        
    Returns:
        Cache key string.
    """
    # Create a stable hash of the parts
    parts_str = json.dumps(parts, sort_keys=True, default=str)
    hash_suffix = hashlib.sha256(parts_str.encode()).hexdigest()[:16]
    
    return f"{REDIS_PREFIX}{namespace}:{hash_suffix}"


def _search_key(query: str, platform: Optional[str], limit: int) -> str:
    """Generate cache key for search results."""
    return _make_key("search", query.lower().strip(), platform, limit)


def _skill_key(name: str, platform: Optional[str]) -> str:
    """Generate cache key for skill lookup."""
    return _make_key("skill", name.lower(), platform)


def _generated_key(description: str, platform: str) -> str:
    """Generate cache key for generated skill."""
    return _make_key("generated", description.strip()[:200], platform)


# ═══════════════════════════════════════════════════════════════════════════════
# Cache Operations
# ═══════════════════════════════════════════════════════════════════════════════

@dataclass(slots=True)
class CacheResult:
    """Result of a cache operation."""
    hit: bool
    data: Optional[Any] = None


def cache_get(key: str) -> CacheResult:
    """
    Get value from cache.
    
    Args:
        key: Cache key.
        
    Returns:
        CacheResult with hit status and data.
    """
    client = _get_redis()
    if client is None:
        return CacheResult(hit=False)
    
    try:
        value = client.get(key)
        
        if value is None:
            return CacheResult(hit=False)
        
        data = json.loads(value)
        logger.debug("Cache hit", extra={"key": key[:50]})
        return CacheResult(hit=True, data=data)
        
    except json.JSONDecodeError as e:
        logger.warning(f"Cache value decode error: {e}")
        return CacheResult(hit=False)
    except Exception as e:
        log_exception(logger, "Cache get failed", e, key=key[:50], include_traceback=False)
        return CacheResult(hit=False)


def cache_set(key: str, value: Any, ttl: int) -> bool:
    """
    Set value in cache with TTL.
    
    Args:
        key: Cache key.
        value: Value to cache (must be JSON serializable).
        ttl: Time-to-live in seconds.
        
    Returns:
        True if cached successfully, False otherwise.
    """
    client = _get_redis()
    if client is None:
        return False
    
    try:
        serialized = json.dumps(value, default=str)
        client.setex(key, ttl, serialized)
        logger.debug("Cache set", extra={"key": key[:50], "ttl": ttl})
        return True
        
    except (TypeError, ValueError) as e:
        logger.warning(f"Cache value serialization error: {e}")
        return False
    except Exception as e:
        log_exception(logger, "Cache set failed", e, key=key[:50], include_traceback=False)
        return False


def cache_delete(key: str) -> bool:
    """Delete a key from cache."""
    client = _get_redis()
    if client is None:
        return False
    
    try:
        client.delete(key)
        logger.debug("Cache delete", extra={"key": key[:50]})
        return True
    except Exception as e:
        log_exception(logger, "Cache delete failed", e, include_traceback=False)
        return False


def cache_invalidate_pattern(pattern: str) -> int:
    """
    Delete all keys matching a pattern.
    
    Args:
        pattern: Glob pattern to match keys.
        
    Returns:
        Number of keys deleted.
    """
    client = _get_redis()
    if client is None:
        return 0
    
    try:
        # Use SCAN to avoid blocking on large keyspaces
        cursor = 0
        deleted = 0
        full_pattern = f"{REDIS_PREFIX}{pattern}"
        
        while True:
            cursor, keys = client.scan(cursor, match=full_pattern, count=100)
            
            if keys:
                client.delete(*keys)
                deleted += len(keys)
            
            if cursor == 0:
                break
        
        if deleted > 0:
            logger.info(f"Cache invalidation: deleted {deleted} keys", extra={"pattern": pattern})
        
        return deleted
        
    except Exception as e:
        log_exception(logger, "Cache invalidation failed", e, pattern=pattern, include_traceback=False)
        return 0


def invalidate_search_cache() -> int:
    """Invalidate all search result caches."""
    return cache_invalidate_pattern("search:*")


def invalidate_all() -> int:
    """Invalidate entire cache."""
    return cache_invalidate_pattern("*")


# ═══════════════════════════════════════════════════════════════════════════════
# High-Level Caching API
# ═══════════════════════════════════════════════════════════════════════════════

P = ParamSpec("P")
T = TypeVar("T")


def cached_search(
    func: Callable[P, T]
) -> Callable[P, T]:
    """
    Decorator for caching search results.
    
    Usage:
        @cached_search
        def search_skills(query: str, platform: str = None, limit: int = 10):
            # ... expensive search ...
            return results
    """
    @wraps(func)
    def wrapper(*args: P.args, **kwargs: P.kwargs) -> T:
        # Extract cache key parameters
        query = kwargs.get("query") or (args[0] if args else "")
        platform = kwargs.get("platform")
        limit = kwargs.get("limit", 10)
        
        key = _search_key(query, platform, limit)
        
        # Try cache
        result = cache_get(key)
        if result.hit:
            return result.data
        
        # Execute function
        data = func(*args, **kwargs)
        
        # Cache result
        if data is not None:
            cache_set(key, data, TTL_SEARCH)
        
        return data
    
    return wrapper


class CacheContext:
    """
    Context manager for cache operations with automatic key management.
    
    Usage:
        with CacheContext("search", query, platform) as cache:
            if cache.hit:
                return cache.data
            
            result = expensive_computation()
            cache.set(result, ttl=3600)
            return result
    """
    
    def __init__(self, namespace: str, *key_parts: Any, ttl: int = TTL_SEARCH):
        self.key = _make_key(namespace, *key_parts)
        self.ttl = ttl
        self.hit = False
        self.data: Optional[Any] = None
    
    def __enter__(self) -> "CacheContext":
        result = cache_get(self.key)
        self.hit = result.hit
        self.data = result.data
        return self
    
    def __exit__(self, *args) -> None:
        pass
    
    def set(self, value: Any, ttl: Optional[int] = None) -> bool:
        """Set the cache value."""
        return cache_set(self.key, value, ttl or self.ttl)


# ═══════════════════════════════════════════════════════════════════════════════
# Search Cache Functions
# ═══════════════════════════════════════════════════════════════════════════════

def get_cached_search(
    query: str,
    platform: Optional[str],
    limit: int
) -> CacheResult:
    """Get cached search results."""
    return cache_get(_search_key(query, platform, limit))


def set_cached_search(
    query: str,
    platform: Optional[str],
    limit: int,
    results: list[dict]
) -> bool:
    """Cache search results."""
    return cache_set(_search_key(query, platform, limit), results, TTL_SEARCH)


def get_cached_skill(name: str, platform: Optional[str]) -> CacheResult:
    """Get cached skill details."""
    return cache_get(_skill_key(name, platform))


def set_cached_skill(name: str, platform: Optional[str], skill: dict) -> bool:
    """Cache skill details."""
    return cache_set(_skill_key(name, platform), skill, TTL_SKILL)


def get_cached_generated(description: str, platform: str) -> CacheResult:
    """Get cached generated skill."""
    return cache_get(_generated_key(description, platform))


def set_cached_generated(description: str, platform: str, skill: dict) -> bool:
    """Cache generated skill."""
    return cache_set(_generated_key(description, platform), skill, TTL_GENERATED)


# ═══════════════════════════════════════════════════════════════════════════════
# Cache Stats
# ═══════════════════════════════════════════════════════════════════════════════

def get_cache_stats() -> dict[str, Any]:
    """Get cache statistics."""
    client = _get_redis()
    
    if client is None:
        return {
            "available": False,
            "enabled": REDIS_ENABLED,
        }
    
    try:
        info = client.info("memory")
        key_count = client.dbsize()
        
        return {
            "available": True,
            "enabled": REDIS_ENABLED,
            "url": REDIS_URL.split("@")[-1],  # Hide password if present
            "used_memory_human": info.get("used_memory_human", "unknown"),
            "key_count": key_count,
            "ttl_search": TTL_SEARCH,
            "ttl_generated": TTL_GENERATED,
        }
    except Exception as e:
        return {
            "available": False,
            "enabled": REDIS_ENABLED,
            "error": str(e)
        }
