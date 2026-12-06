"""S2-M5-05 RealBrokerLeadRepo against a real Postgres (runs only with TEST_DATABASE_URL).

Never point TEST_DATABASE_URL at a database you care about: the fixture drops the
``public`` schema, then runs migrations 0001, 0002 and 0004. Data is synthetic.
"""

import os
import subprocess
import sys
import threading
from pathlib import Path

import pytest
import sqlalchemy as sa
from sqlalchemy.orm import Session

BACKEND = Path(__file__).parent.parent.parent
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from app.contracts import Band, LeadBrief, LeadState, Mode, Score
from app.db.lead_store import RealLeadStore
from app.services.broker_leads import (
    CLOSE_FROM,
    TAKEOVER_FROM,
    LeadNotFound,
    ModeConflict,
    RealBrokerLeadRepo,
)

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
    with eng.begin() as conn:
        conn.execute(sa.text(
            "INSERT INTO users (user_id, email, name, password_hash, role) VALUES "
            "('cust_1', 'c@example.test', 'Customer', 'x', 'customer')"))
    yield eng
    eng.dispose()


def _make_lead(engine, n: int, score: int, band: Band, mode: Mode = Mode.HANDOFF_PENDING,
               with_handoff: bool = True) -> str:
    lead_id, conv_id = f"lead_{n}", f"conv_{n}"
    with engine.begin() as conn:
        conn.execute(sa.text(
            "INSERT INTO conversations (conversation_id, user_id, mode, version) "
            "VALUES (:c, 'cust_1', :m, 0)"), {"c": conv_id, "m": mode.value})
    store = RealLeadStore(URL)
    store.upsert_from_state(LeadState(conversation_id=conv_id, lead_id=lead_id, mode=mode,
                                      score=Score(value=score, band=band)))
    if with_handoff:
        store.save_handoff(LeadBrief(lead_id=lead_id, trigger="human_request",
                                     band=band, score=score))
    return lead_id


def _version(engine, conv_id: str) -> int:
    with engine.connect() as conn:
        return conn.execute(sa.text("SELECT version FROM conversations "
                                    "WHERE conversation_id = :c"), {"c": conv_id}).scalar_one()


def test_list_is_sorted_filtered_and_uses_the_conversation_mode(engine):
    _make_lead(engine, 1, 40, Band.WARM, Mode.AI_ACTIVE, with_handoff=False)
    _make_lead(engine, 2, 85, Band.HOT)
    _make_lead(engine, 3, 72, Band.HOT, Mode.AI_ACTIVE)
    with Session(engine) as db:
        repo = RealBrokerLeadRepo(db)
        got = repo.list_leads()
        assert [s.lead_id for s in got][:3] == ["lead_2", "lead_3", "lead_1"]
        assert got[0].main_interest is None and got[0].mode == Mode.HANDOFF_PENDING
        assert [s.lead_id for s in repo.list_leads(Band.WARM)] == ["lead_1"]
        brief = repo.get_brief("lead_2")
        assert brief is not None and brief.trigger == "human_request"
        assert repo.get_brief("lead_1") is None      # no handoff yet
        assert repo.get_summary("nope") is None


def test_takeover_bumps_version_records_broker_and_second_takeover_conflicts(engine):
    _make_lead(engine, 10, 90, Band.HOT)
    before = _version(engine, "conv_10")
    with Session(engine) as db:
        summary = RealBrokerLeadRepo(db).transition(
            "lead_10", TAKEOVER_FROM, Mode.HUMAN_ACTIVE, "broker_1")
    assert summary.mode == Mode.HUMAN_ACTIVE
    # M2's customer endpoint drops an AI reply when this version changed.
    assert _version(engine, "conv_10") == before + 1
    with engine.connect() as conn:
        taken_by, taken_at = conn.execute(sa.text(
            "SELECT taken_by, taken_at FROM handoffs WHERE lead_id = 'lead_10'")).one()
        lead_mode = conn.execute(sa.text(
            "SELECT mode FROM leads WHERE lead_id = 'lead_10'")).scalar_one()
    assert taken_by == "broker_1" and taken_at is not None and lead_mode == "HUMAN_ACTIVE"

    with Session(engine) as db, pytest.raises(ModeConflict) as err:
        RealBrokerLeadRepo(db).transition("lead_10", TAKEOVER_FROM, Mode.HUMAN_ACTIVE, "b2")
    assert err.value.current == Mode.HUMAN_ACTIVE
    assert _version(engine, "conv_10") == before + 1   # the loser changed nothing


def test_two_brokers_at_the_same_time_exactly_one_wins(engine):
    ids = [_make_lead(engine, 100 + i, 50, Band.WARM) for i in range(15)]
    for lead_id in ids:
        barrier, results = threading.Barrier(2), []

        def attempt(broker: str, lead_id=lead_id, barrier=barrier, results=results):
            with Session(engine) as db:
                barrier.wait()
                try:
                    RealBrokerLeadRepo(db).transition(
                        lead_id, TAKEOVER_FROM, Mode.HUMAN_ACTIVE, broker)
                    results.append("won")
                except ModeConflict:
                    results.append("conflict")

        threads = [threading.Thread(target=attempt, args=(b,)) for b in ("b1", "b2")]
        [t.start() for t in threads]
        [t.join() for t in threads]
        assert sorted(results) == ["conflict", "won"], lead_id
        assert _version(engine, "conv_" + lead_id.split("_")[1]) == 1


def test_release_close_and_unknown_lead(engine):
    _make_lead(engine, 20, 60, Band.WARM)
    with Session(engine) as db:
        repo = RealBrokerLeadRepo(db)
        with pytest.raises(ModeConflict):
            repo.transition("lead_20", {Mode.HUMAN_ACTIVE}, Mode.AI_ACTIVE, "b")
        repo.transition("lead_20", TAKEOVER_FROM, Mode.HUMAN_ACTIVE, "b")
        assert repo.transition("lead_20", {Mode.HUMAN_ACTIVE}, Mode.AI_ACTIVE, "b").mode \
            == Mode.AI_ACTIVE
        assert repo.transition("lead_20", CLOSE_FROM, Mode.CLOSED, "b").mode == Mode.CLOSED
        with pytest.raises(ModeConflict):
            repo.transition("lead_20", CLOSE_FROM, Mode.CLOSED, "b")
        with pytest.raises(LeadNotFound):
            repo.transition("nope", TAKEOVER_FROM, Mode.HUMAN_ACTIVE, "b")


def test_name_phone_with_consent_only_and_brief_before_handoff(engine):
    with engine.begin() as conn:
        conn.execute(sa.text(
            "INSERT INTO users (user_id, email, name, password_hash, role) VALUES "
            "('cust_yes', 'yes@example.test', 'منى', 'x', 'customer'), "
            "('cust_no', 'no@example.test', 'Ali', 'x', 'customer')"))
        conn.execute(sa.text(
            "INSERT INTO user_contacts (user_id, phone, contact_consent) VALUES "
            "('cust_yes', '01011111111', true), ('cust_no', '01022222222', false)"))
        for conv, user in (("conv_yes", "cust_yes"), ("conv_no", "cust_no")):
            conn.execute(sa.text(
                "INSERT INTO conversations (conversation_id, user_id, mode, version) "
                "VALUES (:c, :u, 'AI_ACTIVE', 0)"), {"c": conv, "u": user})
    store = RealLeadStore(URL)
    for conv in ("conv_yes", "conv_no"):
        store.upsert_from_state(LeadState(conversation_id=conv, lead_id=f"lead_{conv}",
                                          score=Score(value=50, band=Band.WARM)))
    store.add_event("lead_conv_yes", 10, "down_payment_confirmed")

    with Session(engine) as db:
        repo = RealBrokerLeadRepo(db)
        yes, no = repo.get_summary("lead_conv_yes"), repo.get_summary("lead_conv_no")
        assert yes.customer_name == "منى" and yes.customer_phone == "01011111111"
        assert no.customer_name == "Ali" and no.customer_phone is None  # no consent

        assert repo.get_brief("lead_conv_yes") is None            # no handoff yet
        brief = repo.current_brief("lead_conv_yes")
        assert brief.trigger == "in_progress" and brief.score == 50
        assert brief.reasons == ["down_payment_confirmed"]
        assert repo.current_brief("nope") is None


def test_brief_lists_every_card_saved_with_the_messages(engine):
    """Three cards in one turn and two in a later one: the broker sees all of them once."""
    lead_id = _make_lead(engine, 9, 30, Band.COLD)
    with engine.begin() as conn:
        for n, cards in enumerate((["NC-1", "NC-2", "NC-3"], None, ["NC-3", "NC-4"])):
            conn.execute(sa.text(
                "INSERT INTO messages (message_id, conversation_id, role, text, "
                "card_listing_ids, created_at) VALUES (:m, 'conv_9', 'ai', 'x', :cards, "
                "now() + make_interval(secs => :n))"),
                {"m": f"msg_9_{n}", "cards": cards, "n": n})
    with Session(engine) as db:
        repo = RealBrokerLeadRepo(db)
        brief = repo.get_brief(lead_id)
        assert [u.listing_id for u in brief.matched_units] == ["NC-1", "NC-2", "NC-3", "NC-4"]
        assert brief.summary_text and "4" in brief.summary_text
        current = repo.current_brief(lead_id)
        assert len(current.matched_units) == 4
