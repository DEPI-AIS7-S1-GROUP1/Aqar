"""S2-M5-06 RealAnalyticsRepo and GET /broker/analytics against a real Postgres.

Runs only with TEST_DATABASE_URL. Never point it at a database you care about: the
fixture drops the ``public`` schema, then runs migrations 0001, 0002 and 0004.
The data is written through RealLeadStore, so the test reads the JSONB shape that
the writer really produces. All data is synthetic.
"""

import os
import subprocess
import sys
from pathlib import Path

import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

BACKEND = Path(__file__).parent.parent.parent
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from app.api.v1.broker import broker_only
from app.contracts import Band, LeadState, Mode, Score, Slot, Slots
from app.core.db import get_session
from app.db.lead_store import RealLeadStore
from app.main import app
from app.services.analytics import RealAnalyticsRepo, clear_cache

URL = os.getenv("TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(not URL, reason="TEST_DATABASE_URL is not set")


def _sa_url() -> str:
    url = URL.replace("postgres://", "postgresql://", 1)
    return url.replace("postgresql://", "postgresql+psycopg://", 1) if "+psycopg" not in url else url


@pytest.fixture(scope="module")
def engine():
    eng = sa.create_engine(_sa_url())
    with eng.begin() as conn:
        conn.execute(sa.text("DROP SCHEMA public CASCADE"))
        conn.execute(sa.text("CREATE SCHEMA public"))
    env = {**os.environ, "DATABASE_URL": URL}
    for target in ("0002", "0004"):
        subprocess.run([sys.executable, "-m", "alembic", "upgrade", target],
                       cwd=BACKEND, env=env, check=True, capture_output=True)
    yield eng
    eng.dispose()


@pytest.fixture
def clean(engine):
    with engine.begin() as conn:
        conn.execute(sa.text("TRUNCATE leads, listing_views CASCADE"))
    yield engine


def _lead(n: int, band: Band, areas: list[str] | None, confirmed: bool) -> None:
    slots = Slots(areas=Slot(value=areas, confirmed=confirmed))
    RealLeadStore(URL).upsert_from_state(LeadState(
        conversation_id=f"conv_{n}", lead_id=f"lead_{n}", mode=Mode.AI_ACTIVE,
        slots=slots, score=Score(value=50, band=band)))


def _views(engine, listing_id: str, times: int) -> None:
    with engine.begin() as conn:
        for _ in range(times):
            conn.execute(sa.text("INSERT INTO listing_views (listing_id) VALUES (:l)"),
                         {"l": listing_id})


def test_empty_database_gives_zero_bands_and_empty_lists(clean):
    with Session(clean) as db:
        repo = RealAnalyticsRepo(db)
        assert repo.leads_by_band() == {"hot": 0, "warm": 0, "cold": 0}
        assert repo.top_areas(5) == [] and repo.top_listings(5) == []


def test_bands_are_counted(clean):
    _lead(1, Band.HOT, None, False)
    _lead(2, Band.HOT, None, False)
    _lead(3, Band.COLD, None, False)
    with Session(clean) as db:
        assert RealAnalyticsRepo(db).leads_by_band() == {"hot": 2, "warm": 0, "cold": 1}


def test_only_confirmed_areas_count_and_a_lead_counts_an_area_once(clean):
    _lead(1, Band.HOT, ["new_cairo", "sheikh_zayed"], True)
    _lead(2, Band.WARM, ["new_cairo"], True)
    _lead(3, Band.COLD, ["new_cairo", "new_cairo"], True)      # duplicate inside one lead
    _lead(4, Band.COLD, ["october"], False)                    # not confirmed: ignored
    _lead(5, Band.COLD, None, True)                            # confirmed but unknown value
    _lead(6, Band.COLD, ["", "  "], True)                      # blank values: ignored
    with Session(clean) as db:
        top = RealAnalyticsRepo(db).top_areas(5)
    assert [(i.key, i.count) for i in top] == [("new_cairo", 3), ("sheikh_zayed", 1)]


def test_a_lead_with_a_malformed_slots_row_does_not_break_the_query(clean):
    _lead(1, Band.HOT, ["new_cairo"], True)
    with clean.begin() as conn:     # slots is a JSON object per CHECK, but areas may be odd
        conn.execute(sa.text(
            "UPDATE leads SET slots = '{\"areas\": {\"value\": \"new_cairo\", "
            "\"confirmed\": true}}'::jsonb WHERE lead_id = 'lead_1'"))
        conn.execute(sa.text(
            "INSERT INTO leads (lead_id, conversation_id, score, band, mode, slots) "
            "VALUES ('lead_2', 'conv_2', 1, 'cold', 'AI_ACTIVE', '{}'::jsonb)"))
    with Session(clean) as db:
        assert RealAnalyticsRepo(db).top_areas(5) == []


def test_top_areas_limit_and_tie_order(clean):
    for n, area in enumerate(["b_area", "a_area", "c_area"], start=1):
        _lead(n, Band.WARM, [area], True)
    with Session(clean) as db:
        top = RealAnalyticsRepo(db).top_areas(2)
    assert [i.key for i in top] == ["a_area", "b_area"]        # equal counts: A to Z


def test_top_listings_by_views(clean):
    _views(clean, "listing_b", 3)
    _views(clean, "listing_a", 3)
    _views(clean, "listing_c", 1)
    with Session(clean) as db:
        top = RealAnalyticsRepo(db).top_listings(2)
    assert [(i.key, i.count) for i in top] == [("listing_a", 3), ("listing_b", 3)]


def test_endpoint_end_to_end_with_use_real_leads(clean, monkeypatch):
    monkeypatch.setenv("USE_REAL_LEADS", "1")
    monkeypatch.setitem(sys.modules, "app.core.metrics", None)
    clear_cache()
    _lead(1, Band.HOT, ["new_cairo"], True)
    _views(clean, "listing_a", 2)

    def _session():
        with Session(clean) as db:
            yield db

    app.dependency_overrides[broker_only] = lambda: {"user_id": "b", "email": "x", "role": "broker"}
    app.dependency_overrides[get_session] = _session
    try:
        body = TestClient(app).get("/api/v1/broker/analytics").json()
    finally:
        app.dependency_overrides.clear()
        clear_cache()
    assert body == {
        "leads_by_band": {"hot": 1, "warm": 0, "cold": 0},
        "top_areas": [{"key": "new_cairo", "count": 1}],
        "top_listings": [{"key": "listing_a", "count": 2}],
        "p95_latency_ms": None,
        "cache_hit_rate": None,
    }
