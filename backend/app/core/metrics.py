"""Runtime numbers for the broker dashboard (GET /broker/analytics).

``snapshot()`` is what ``app.services.analytics.read_runtime_metrics`` reads:

* ``p95_latency_ms``: 95th percentile of the chat reply time, i.e. the duration of
  ``POST /conversations/{id}/messages`` as recorded by ``RequestTrackingMiddleware``
  (app/core/middleware.py). That request includes the agent turn, so it is the time
  the customer waits for an answer. Polling and other fast routes are left out on
  purpose: they would hide a slow agent.
* ``cache_hit_rate``: hits / (hits + misses) of the listing search cache.

No data is ``None``, never 0. Both are per process and start empty after a restart
(the middleware keeps the last 1000 durations of each route in memory).
"""

from __future__ import annotations

import math

from app.core.cache import get_metrics as cache_metrics
from app.core.middleware import get_duration_store

CHAT_REPLY_ROUTE = "/api/v1/conversations/{conversation_id}/messages"


def p95(values: list[float]) -> float | None:
    """Nearest-rank 95th percentile; None for no values."""
    clean = sorted(v for v in values if isinstance(v, (int, float)) and math.isfinite(v))
    if not clean:
        return None
    rank = math.ceil(0.95 * len(clean))
    return round(float(clean[rank - 1]), 1)


def snapshot() -> dict[str, float | None]:
    counts = cache_metrics()
    total = counts.get("hits", 0) + counts.get("misses", 0)
    return {
        "p95_latency_ms": p95(get_duration_store().get_route(CHAT_REPLY_ROUTE)),
        "cache_hit_rate": counts.get("hits", 0) / total if total else None,
    }
