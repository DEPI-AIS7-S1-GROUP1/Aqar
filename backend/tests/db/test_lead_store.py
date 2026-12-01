"""S2-M5-04: migration 0004 and RealLeadStore.

Static part (always runs, no database): main_interest is built from confirmed slots
only, and bad input is refused before any database call.

Live part (runs only when TEST_DATABASE_URL is set): upgrade to 0004, downgrade to
0001, upgrade again, then write leads, events and handoffs through RealLeadStore.
Never point TEST_DATABASE_URL at a database you care about: the test drops the tables.
Test data is synthetic: no names, no phones.
"""

import os
import subprocess
import sys
from pathlib import Path

import pytest
import sqlalchemy as sa

BACKEND = Path(__file__).parent.parent.parent
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from app.contracts import Band, LeadBrief, LeadState, Mode, Score, Slot, Slots
from app.db.lead_store import RealLeadStore, build_main_interest

NEW_TABLES = {"leads", "lead_events", "handoffs", "listing_views"}


def _state(lead_id="lead-t1", conversation_id="conv-t1", **kwargs) -> LeadState:
    return LeadState(lead_id=lead_id, conversation_id=conversation_id, **kwargs)


# ---------- main_interest (no database) ----------

def test_main_interest_uses_confirmed_slots_only():
    slots = Slots(
        areas=Slot[list[str]](value=["new_cairo"], confirmed=True),
        unit_type=Slot[str](value="apartment", confirmed=False),
        bedrooms_min=Slot[int](value=3, confirmed=True),
    )
    assert build_main_interest(slots) == "new_cairo, 3 bedrooms"


def test_main_interest_is_none_when_nothing_is_confirmed():
    assert build_main_interest(Slots()) is None
    slots = Slots(areas=Slot[list[str]](value=["new_cairo"], confirmed=False))
    assert build_main_interest(slots) is None


def test_main_interest_keeps_a_real_zero():
    slots = Slots(bedrooms_min=Slot[int](value=0, confirmed=True))
    assert build_main_interest(slots) == "0 bedrooms"


def test_main_interest_ignores_a_confirmed_but_unknown_value():
    slots = Slots(bedrooms_min=Slot[int](value=None, confirmed=True),
                  areas=Slot[list[str]](value=[], confirmed=True))
    assert build_main_interest(slots) is None


# ---------- input checks (no database: they fail before connecting) ----------

@pytest.fixture
def offline_store():
    return RealLeadStore("postgresql://nobody@127.0.0.1:1/none")


@pytest.mark.parametrize("reason", ["", "   ", None])
def test_event_without_reason_is_refused(offline_store, reason):
    with pytest.raises(ValueError):
        offline_store.add_event("lead-t1", 10, reason)


@pytest.mark.parametrize("delta", [1.5, True, "10"])
def test_event_delta_must_be_int(offline_store, delta):
    with pytest.raises(TypeError):
        offline_store.add_event("lead-t1", delta, "confirmed budget")


def test_handoff_without_trigger_is_refused(offline_store):
    brief = LeadBrief(lead_id="lead-t1", trigger=" ", band=Band.HOT, score=80)
    with pytest.raises(ValueError):
        offline_store.save_handoff(brief)


def test_store_needs_a_database_url(monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    with pytest.raises(RuntimeError):
        RealLeadStore()


# ---------- live database (optional) ----------

LIVE_URL = os.environ.get("TEST_DATABASE_URL")
live = pytest.mark.skipif(not LIVE_URL, reason="TEST_DATABASE_URL not set")


def _alembic(*args: str) -> None:
    env = {**os.environ, "DATABASE_URL": LIVE_URL}
    subprocess.run([sys.executable, "-m", "alembic", *args], cwd=BACKEND, env=env, check=True)


def _tables(engine) -> set[str]:
    return set(sa.inspect(engine).get_table_names())


@pytest.fixture(scope="module")
def engine():
    url = LIVE_URL.replace("postgresql://", "postgresql+psycopg://", 1)
    eng = sa.create_engine(url)
    # Explicit targets: until the merge there is more than one head.
    _alembic("downgrade", "base")
    _alembic("upgrade", "0004")
    assert NEW_TABLES <= _tables(eng)
    _alembic("downgrade", "0001")
    assert not (NEW_TABLES & _tables(eng))
    assert "listings" in _tables(eng)          # 0001 is untouched
    _alembic("upgrade", "0004")
    yield eng
    _alembic("downgrade", "base")
    eng.dispose()


@pytest.fixture
def store(engine):
    with engine.begin() as conn:
        conn.execute(sa.text("TRUNCATE leads, lead_events, handoffs, listing_views"))
    return RealLeadStore(LIVE_URL)


def _one(engine, sql, **params):
    with engine.connect() as conn:
        return conn.execute(sa.text(sql), params).mappings().one()


@live
def test_upsert_inserts_then_updates(engine, store):
    store.upsert_from_state(_state())
    row = _one(engine, "SELECT * FROM leads WHERE lead_id = 'lead-t1'")
    assert (row["score"], row["band"], row["mode"], row["version"]) == (0, "cold", "AI_ACTIVE", 1)
    assert row["user_id"] is None and row["main_interest"] is None
    # Unknown slot values stay null in jsonb, never 0.
    assert row["slots"]["budget_total_egp"] == {"value": None, "confirmed": False}

    store.upsert_from_state(_state(
        mode=Mode.HANDOFF_PENDING,
        score=Score(value=75, band=Band.HOT, reasons=["timeline 0-3m"]),
        slots=Slots(areas=Slot[list[str]](value=["new_cairo"], confirmed=True)),
    ))
    row = _one(engine, "SELECT * FROM leads WHERE lead_id = 'lead-t1'")
    assert (row["score"], row["band"], row["mode"], row["version"]) == (75, "hot",
                                                                       "HANDOFF_PENDING", 2)
    assert row["main_interest"] == "new_cairo"
    assert row["updated_at"] >= row["created_at"]


@live
def test_lead_cannot_move_to_another_conversation(store):
    store.upsert_from_state(_state())
    with pytest.raises(ValueError):
        store.upsert_from_state(_state(conversation_id="conv-other"))
    with pytest.raises(ValueError):
        store.upsert_from_state(_state(lead_id="lead-other"))   # same conversation


@live
def test_events_are_stored_with_their_reason(engine, store):
    store.upsert_from_state(_state())
    store.add_event("lead-t1", 15, "  confirmed down payment ")
    store.add_event("lead-t1", -5, "objection on price")
    with engine.connect() as conn:
        rows = conn.execute(sa.text(
            "SELECT delta, reason FROM lead_events WHERE lead_id = 'lead-t1' ORDER BY event_id"
        )).all()
    assert [tuple(r) for r in rows] == [(15, "confirmed down payment"), (-5, "objection on price")]


@live
def test_database_refuses_a_blank_reason(engine, store):
    store.upsert_from_state(_state())
    with pytest.raises(sa.exc.IntegrityError), engine.begin() as conn:
        conn.execute(sa.text(
            "INSERT INTO lead_events (lead_id, delta, reason) VALUES ('lead-t1', 1, '  ')"
        ))


@live
def test_event_and_handoff_need_an_existing_lead(store):
    with pytest.raises(LookupError):
        store.add_event("lead-missing", 10, "confirmed budget")
    with pytest.raises(LookupError):
        store.save_handoff(LeadBrief(lead_id="lead-missing", trigger="human_request",
                                     band=Band.WARM, score=50))


@live
def test_handoff_stores_the_brief(engine, store):
    store.upsert_from_state(_state())
    brief = LeadBrief(lead_id="lead-t1", trigger="human_request", band=Band.HOT, score=80,
                      unconfirmed=["bedrooms_min"], summary_text="عميل مهتم بالتجمع الخامس")
    store.save_handoff(brief)
    row = _one(engine, "SELECT * FROM handoffs WHERE lead_id = 'lead-t1'")
    assert row["trigger"] == "human_request"
    assert row["taken_by"] is None and row["taken_at"] is None
    assert LeadBrief.model_validate(row["brief"]) == brief      # Arabic survives the round trip


@live
def test_taken_by_and_taken_at_go_together(engine, store):
    store.upsert_from_state(_state())
    store.save_handoff(LeadBrief(lead_id="lead-t1", trigger="score_hot", band=Band.HOT, score=72))
    with pytest.raises(sa.exc.IntegrityError), engine.begin() as conn:
        conn.execute(sa.text("UPDATE handoffs SET taken_by = 'broker-t1'"))
