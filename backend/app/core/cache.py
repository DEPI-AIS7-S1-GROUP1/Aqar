"""Redis cache for RAG search results.

Key format: search:v{data_version}:{query_hash}
where query_hash = sha256(normalized query JSON)

data_version = max updated_at timestamp from rag_chunks (rounded to minute)
to invalidate automatically when Member 3 imports new docs.

If Redis is unavailable, logs once and falls back to no-cache mode.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
from typing import Any

logger = logging.getLogger(__name__)


class SearchCache:
    """Redis cache for RAG search results with graceful fallback."""

    def __init__(self, redis_url: str | None = None, ttl: int = 600):
        """Initialize cache with optional Redis URL and TTL (default 10 minutes)."""
        self.redis_url = redis_url or os.getenv("REDIS_URL")
        self.ttl = ttl
        self._client = None
        self._disabled = False
        self._logged_unavailable = False

    def _get_client(self):
        """Lazy Redis connection. Returns None if unavailable."""
        if self._disabled:
            return None
        
        if self._client is None:
            if not self.redis_url:
                self._disabled = True
                if not self._logged_unavailable:
                    logger.warning("REDIS_URL not set, search cache disabled")
                    self._logged_unavailable = True
                return None
            
            try:
                import redis
                self._client = redis.from_url(self.redis_url, decode_responses=True)
                # Test connection
                self._client.ping()
            except Exception as e:  # noqa: BLE001 - any Redis failure disables the cache
                self._disabled = True
                if not self._logged_unavailable:
                    logger.warning(f"Redis unavailable, search cache disabled: {e}")
                    self._logged_unavailable = True
                self._client = None
        
        return self._client

    def _make_key(self, data_version: str, query_params: dict[str, Any]) -> str:
        """Generate cache key from data version and normalized query params."""
        # Normalize query params to consistent JSON
        normalized = json.dumps(query_params, sort_keys=True, ensure_ascii=False)
        query_hash = hashlib.sha256(normalized.encode()).hexdigest()
        return f"search:v{data_version}:{query_hash}"

    def get(self, data_version: str, query_params: dict[str, Any]) -> list[dict[str, Any]] | None:
        """Retrieve cached search results. Returns None on miss or error."""
        client = self._get_client()
        if client is None:
            return None
        
        key = self._make_key(data_version, query_params)
        try:
            cached = client.get(key)
            if cached:
                return json.loads(cached)
        except Exception as e:  # noqa: BLE001 - a cache error must never fail a search
            if not self._logged_unavailable:
                logger.warning(f"Redis get failed, continuing without cache: {e}")
                self._logged_unavailable = True
        return None

    def set(self, data_version: str, query_params: dict[str, Any], results: list[dict[str, Any]]) -> None:
        """Store search results in cache. Silently fails on error."""
        client = self._get_client()
        if client is None:
            return
        
        key = self._make_key(data_version, query_params)
        try:
            serialized = json.dumps(results, ensure_ascii=False)
            client.setex(key, self.ttl, serialized)
        except Exception as e:  # noqa: BLE001 - a cache error must never fail a search
            if not self._logged_unavailable:
                logger.warning(f"Redis set failed, continuing without cache: {e}")
                self._logged_unavailable = True


# Global cache instance
_cache: SearchCache | None = None


def get_cache() -> SearchCache:
    """Get or create the global cache instance."""
    global _cache
    if _cache is None:
        _cache = SearchCache()
    return _cache


# Metrics: track hits and misses
_metrics = {"hits": 0, "misses": 0}


def record_hit() -> None:
    """Increment cache hit counter."""
    _metrics["hits"] += 1


def record_miss() -> None:
    """Increment cache miss counter."""
    _metrics["misses"] += 1


def get_metrics() -> dict[str, int]:
    """Return current cache metrics."""
    return _metrics.copy()
