"""S2-M5-06 broker analytics: leads by band, top areas, top listings, latency, cache.

Same pattern as broker_leads.py: a Protocol, a fake, a real class, and a dependency
that reads ``USE_REAL_LEADS`` (the analytics read the tables of S2-M5-04).

Where each number comes from (counting in SQL, no LLM anywhere):

* ``leads_by_band``   COUNT of ``leads`` grouped by band. The three bands are always
                      present. A band with no leads is a real 0 (we counted), not unknown.
* ``top_areas``       areas in ``leads.slots`` where the customer CONFIRMED the areas
                      slot. Unconfirmed areas are guesses and are not counted (same rule
                      as the score).
* ``top_listings``    COUNT of ``listing_views`` per listing (one row = one view event).
* ``p95_latency_ms``  and ``cache_hit_rate`` come from ``app.core.metrics.snapshot()``
                      (Member 2). Until that module exists, or when it has no usable
                      number, both are None. Unknown is None, never 0.

The result is cached for 30 seconds (sprint spec), in this process only.
Privacy: only canonical area ids, listing ids and counts leave this module.
"""

from __future__ import annotations

import importlib
import logging
import math
import threading
import time
from collections.abc import Callable
from typing import Annotated, Any, Protocol

from fastapi import Depends
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.contracts import AnalyticsResult, Band, CountItem
from app.core.db import get_session
from app.core.switches import use_real

logger = logging.getLogger(__name__)

TOP_N = 5
CACHE_TTL_SECONDS = 30.0
BAND_KEYS: tuple[str, ...] = ("hot", "warm", "cold")  # same order as the contract example

assert set(BAND_KEYS) == {b.value for b in Band}  # a new Band must be added here too


class AnalyticsRepo(Protocol):
    """The counting side. Metrics are read separately (they do not live in Postgres)."""

    def leads_by_band(self) -> dict[str, int]:
        """Lead count per band. Must contain every key of BAND_KEYS."""
        ...

    def top_areas(self, limit: int) -> list[CountItem]:
        """Confirmed areas, most requested first. Ties: key A to Z."""
        ...

    def top_listings(self, limit: int) -> list[CountItem]:
        """Listings by number of views, most viewed first. Ties: key A to Z."""
        ...


# --------------------------------------------------------------------------- metrics


def _number_or_none(value: Any) -> float | None:
    """A finite real number, else None. A bool is not a number here."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if math.isfinite(number) else None


def read_runtime_metrics() -> tuple[float | None, float | None]:
    """(p95_latency_ms, cache_hit_rate) from app.core.metrics.snapshot(), else (None, None).

    ASSUMPTION (not verified, the module is Member 2's and is not in the repo yet):
    ``snapshot()`` returns a dict with the keys ``p95_latency_ms`` and ``cache_hit_rate``.
    Anything else (module missing, other shape, error, NaN) gives None, never 0.
    """
    try:
        # import_module, not "from app.core import metrics": it always goes through
        # sys.modules, so tests can replace or hide the module.
        metrics = importlib.import_module("app.core.metrics")
    except ImportError:
        return None, None
    try:
        snap = metrics.snapshot()
    except Exception as exc:  # noqa: BLE001  metrics must never break the dashboard
        logger.warning("metrics snapshot failed: %s", type(exc).__name__)
        return None, None
    if not isinstance(snap, dict):
        return None, None
    return _number_or_none(snap.get("p95_latency_ms")), _number_or_none(snap.get("cache_hit_rate"))


# --------------------------------------------------------------------------- cache


class TtlCache:
    """One cached value that expires after ``ttl`` seconds. Thread-safe.

    The clock is injectable so a test does not have to sleep.
    """

    def __init__(self, ttl: float = CACHE_TTL_SECONDS,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self._ttl = ttl
        self._clock = clock
        self._lock = threading.Lock()
        self._entry: tuple[str, float, AnalyticsResult] | None = None

    def get(self, source: str) -> AnalyticsResult | None:
        with self._lock:
            if self._entry is None:
                return None
            cached_source, stored_at, value = self._entry
            if cached_source != source or self._clock() - stored_at >= self._ttl:
                return None
            return value.model_copy(deep=True)

    def put(self, source: str, value: AnalyticsResult) -> None:
        with self._lock:
            self._entry = (source, self._clock(), value.model_copy(deep=True))

    def clear(self) -> None:
        with self._lock:
            self._entry = None


_cache = TtlCache()


def clear_cache() -> None:
    _cache.clear()


def build_analytics(repo: AnalyticsRepo, source: str, *, cache: TtlCache | None = None,
                    metrics_reader: Callable[[], tuple[float | None, float | None]]
                    = read_runtime_metrics) -> AnalyticsResult:
    """The result for the dashboard. ``source`` names the data source ("real" or "fake")
    so a cached fake result is never served as real data (and the other way round)."""
    cache = _cache if cache is None else cache
    hit = cache.get(source)
    if hit is not None:
        return hit

    counted = repo.leads_by_band()
    # Always the three bands, in contract order, so the frontend never has to guess.
    by_band = {key: int(counted.get(key, 0)) for key in BAND_KEYS}
    p95, hit_rate = metrics_reader()
    result = AnalyticsResult(
        leads_by_band=by_band,
        top_areas=repo.top_areas(TOP_N),
        top_listings=repo.top_listings(TOP_N),
        p95_latency_ms=p95,
        cache_hit_rate=hit_rate,
    )
    cache.put(source, result)
    return result


# --------------------------------------------------------------------------- fake


class FakeAnalyticsRepo:
    """In-memory counts. Default data is synthetic (the Appendix A example)."""

    def __init__(self, bands: dict[str, int] | None = None,
                 areas: list[CountItem] | None = None,
                 listings: list[CountItem] | None = None) -> None:
        self._bands = {"hot": 3, "warm": 5, "cold": 9} if bands is None else dict(bands)
        self._areas = ([CountItem(key="new_cairo", count=7), CountItem(key="sheikh_zayed", count=4)]
                       if areas is None else list(areas))
        self._listings = ([CountItem(key="listing_demo1", count=12),
                           CountItem(key="listing_demo2", count=5)]
                          if listings is None else list(listings))

    def leads_by_band(self) -> dict[str, int]:
        return dict(self._bands)

    def top_areas(self, limit: int) -> list[CountItem]:
        return [i.model_copy() for i in self._areas[:limit]]

    def top_listings(self, limit: int) -> list[CountItem]:
        return [i.model_copy() for i in self._listings[:limit]]


# --------------------------------------------------------------------------- real

_BANDS_SQL = text("SELECT band, count(*) AS n FROM leads GROUP BY band")

# Only leads whose areas slot is confirmed. jsonb_array_elements_text fails on a
# non-array, and Postgres does not promise to run WHERE first, so the CASE guards
# the call itself. DISTINCT: one lead that lists an area twice counts once.
_AREAS_SQL = text("""
SELECT a.area AS key, count(*) AS n
FROM (
    SELECT DISTINCT l.lead_id, btrim(area) AS area
    FROM leads l
    CROSS JOIN LATERAL jsonb_array_elements_text(
        CASE WHEN l.slots -> 'areas' ->> 'confirmed' = 'true'
              AND jsonb_typeof(l.slots -> 'areas' -> 'value') = 'array'
             THEN l.slots -> 'areas' -> 'value'
             ELSE '[]'::jsonb END
    ) AS area
) a
WHERE a.area <> ''
GROUP BY a.area
ORDER BY n DESC, a.area ASC
LIMIT :limit
""")

_LISTINGS_SQL = text("""
SELECT listing_id AS key, count(*) AS n
FROM listing_views
GROUP BY listing_id
ORDER BY n DESC, listing_id ASC
LIMIT :limit
""")


class RealAnalyticsRepo:
    """Postgres counts over leads and listing_views (migration 0004). Read-only."""

    def __init__(self, db: Session) -> None:
        self.db = db

    def leads_by_band(self) -> dict[str, int]:
        counts = {key: 0 for key in BAND_KEYS}
        for row in self.db.execute(_BANDS_SQL):
            counts[row.band] = row.n   # a CHECK constraint keeps band inside BAND_KEYS
        return counts

    def top_areas(self, limit: int) -> list[CountItem]:
        return [CountItem(key=r.key, count=r.n)
                for r in self.db.execute(_AREAS_SQL, {"limit": limit})]

    def top_listings(self, limit: int) -> list[CountItem]:
        return [CountItem(key=r.key, count=r.n)
                for r in self.db.execute(_LISTINGS_SQL, {"limit": limit})]


# ------------------------------------------------------------------- dependency

_FAKE = FakeAnalyticsRepo()


def get_analytics_repo(db: Annotated[Session, Depends(get_session)]) -> AnalyticsRepo:
    """Real repo when USE_REAL_LEADS=1, otherwise the in-memory fake."""
    if use_real("USE_REAL_LEADS"):
        return RealAnalyticsRepo(db)
    return _FAKE


def source_name() -> str:
    """Cache key part: which kind of repo is active right now."""
    return "real" if use_real("USE_REAL_LEADS") else "fake"
