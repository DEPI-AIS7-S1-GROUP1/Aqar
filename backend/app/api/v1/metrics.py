"""Metrics endpoint for monitoring.

Exposes per-route latency statistics, error rates, and cache metrics.
"""

import statistics
from fastapi import APIRouter

from app.core.cache import get_metrics
from app.core.middleware import get_duration_store

router = APIRouter()


def _compute_percentile(values: list[float], percentile: float) -> float:
    """Compute percentile from a list of values.
    
    Args:
        values: List of numeric values
        percentile: Percentile to compute (0-100)
    
    Returns:
        Percentile value, or 0 if list is empty
    """
    if not values:
        return 0.0
    if len(values) == 1:
        return values[0]
    
    sorted_values = sorted(values)
    index = (len(sorted_values) - 1) * (percentile / 100.0)
    lower = int(index)
    upper = lower + 1
    
    if upper >= len(sorted_values):
        return sorted_values[-1]
    
    weight = index - lower
    return sorted_values[lower] * (1 - weight) + sorted_values[upper] * weight


@router.get(
    "",
    summary="Service metrics",
    description="Returns per-route latency statistics, error rates, and cache metrics.",
)
def get_service_metrics() -> dict:
    """Get service metrics including per-route statistics and cache."""
    duration_store = get_duration_store()
    all_durations = duration_store.get_all()
    
    # Compute per-route statistics
    routes = {}
    for route, durations in all_durations.items():
        if not durations:
            continue
        
        routes[route] = {
            "count": len(durations),
            "p50_ms": round(_compute_percentile(durations, 50), 1),
            "p95_ms": round(_compute_percentile(durations, 95), 1),
        }
    
    # Cache metrics
    cache_metrics = get_metrics()
    total = cache_metrics["hits"] + cache_metrics["misses"]
    hit_rate = cache_metrics["hits"] / total if total > 0 else 0.0
    
    return {
        "routes": routes,
        "cache": {
            "hits": cache_metrics["hits"],
            "misses": cache_metrics["misses"],
            "hit_rate": round(hit_rate, 3),
        }
    }
