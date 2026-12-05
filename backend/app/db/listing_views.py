"""S2-M5-03 listing-view events: who looked at which unit.

One row per view in ``listing_views`` (migration 0004, S2-M5-04). Stored: the listing id,
an opaque ``user_id`` (an id, never an email, name or phone) and the time. Nothing else:
no IP, no user agent, no request body. Nothing is logged here.

The real store sits behind the same switch as the other M5 tables (``USE_REAL_LEADS=1``);
without it a process-local in-memory store is used, so the endpoint works before
migration 0004 is merged. Routers call ``get_listing_view_store()``, never the classes.
"""

from __future__ import annotations

import os
import threading
from dataclasses import dataclass
from datetime import UTC, datetime
from functools import lru_cache
from typing import Protocol

from app.core.switches import use_real


class ListingViewStore(Protocol):
    def record(self, listing_id: str, user_id: str | None) -> None: ...


@dataclass(frozen=True)
class ListingView:
    listing_id: str
    user_id: str | None
    at: datetime


class InMemoryListingViewStore:
    """Fake: keeps views in this process only. Used until USE_REAL_LEADS=1."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.views: list[ListingView] = []

    def record(self, listing_id: str, user_id: str | None) -> None:
        with self._lock:
            self.views.append(ListingView(listing_id, user_id, datetime.now(UTC)))


def _plain_url(url: str) -> str:
    """psycopg wants postgresql://; Alembic-style URLs may carry +psycopg."""
    if url.startswith("postgres://"):
        url = "postgresql://" + url[len("postgres://"):]
    return url.replace("postgresql+psycopg://", "postgresql://", 1)


_INSERT = "INSERT INTO listing_views (listing_id, user_id) VALUES (%s, %s)"


class PostgresListingViewStore:
    """Writes to ``listing_views`` (DATABASE_URL). One short transaction per call."""

    def __init__(self, database_url: str | None = None) -> None:
        url = database_url or os.getenv("DATABASE_URL")
        if not url:
            raise RuntimeError("DATABASE_URL is not set")
        self.url = _plain_url(url)

    def record(self, listing_id: str, user_id: str | None) -> None:
        import psycopg  # imported here so the fake path needs no database driver

        with psycopg.connect(self.url) as conn:
            conn.execute(_INSERT, (listing_id, user_id))


@lru_cache(maxsize=1)
def _fake_store() -> InMemoryListingViewStore:
    return InMemoryListingViewStore()


def get_listing_view_store() -> ListingViewStore:
    """Real store when USE_REAL_LEADS=1, otherwise the in-memory fake."""
    if use_real("USE_REAL_LEADS"):
        return PostgresListingViewStore()
    return _fake_store()
