"""Metrics endpoint for monitoring.

Exposes cache hit/miss counters for search operations.
"""

from fastapi import APIRouter

from app.core.cache import get_metrics

router = APIRouter()


@router.get(
    "",
    summary="Service metrics",
    description="Returns operational metrics including cache hit/miss counters.",
)
def get_service_metrics() -> dict:
    """Get service metrics including cache statistics."""
    cache_metrics = get_metrics()
    
    total = cache_metrics["hits"] + cache_metrics["misses"]
    hit_rate = cache_metrics["hits"] / total if total > 0 else 0.0
    
    return {
        "cache": {
            "hits": cache_metrics["hits"],
            "misses": cache_metrics["misses"],
            "hit_rate": round(hit_rate, 3),
        }
    }
