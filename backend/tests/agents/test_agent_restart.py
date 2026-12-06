"""Agent state survives an API restart (manual test bug: slots re-asked after a restart).

Cause: the graph state lived in an InMemorySaver inside the process. A restart (Render
restarts and sleeps often) started every conversation from an empty LeadState, so a
customer with all slots confirmed was asked "المقدم المتاح ده كام؟" again.
"""

import os
import uuid

import pytest

from app.agent.deps import AgentDeps
from app.agent.graph import RealAgent, build_checkpointer
from app.agent.nodes import ask
from app.contracts import Slot
from app.services.fakes import FakeLeadStore, FakeListingRepo, FakeRag
from tests.agents.test_slot_confirmation import TRACE, _patch_llm

FIRST, LATER = TRACE[:3], TRACE[3:]  # area, down payment, monthly | timeline, purpose


def _deps():
    from app.finance.service import RealFinance

    return AgentDeps(repo=FakeListingRepo(), finance=RealFinance(), rag=FakeRag(),
                     lead_store=FakeLeadStore())


def _run(agent, conv, turns):
    return [agent.run_turn(conv, text) for text, _ in turns]


def _assert_continued(turns):
    purpose = turns[-1]
    slots = purpose.lead_state.slots
    assert slots.areas == Slot(value=["sheikh_zayed"], confirmed=True)
    assert slots.down_payment_available_egp == Slot(value=2_000_000, confirmed=True)
    assert slots.monthly_capacity_egp == Slot(value=40_000, confirmed=True)
    assert slots.timeline.confirmed and slots.purpose.confirmed
    asked_again = {ask._fallback_question(name) for name in ("area", "down_payment", "monthly")}
    for turn in turns:
        assert turn.reply_text not in asked_again  # nothing already confirmed is re-asked
        assert turn.card_listing_ids               # slots complete: units are matched


def test_state_lives_in_the_checkpointer_not_the_agent_instance(monkeypatch):
    _patch_llm(monkeypatch)
    saver = build_checkpointer("")  # no DATABASE_URL: in memory
    _run(RealAgent(_deps(), checkpointer=saver), "conv-restart-mem", FIRST)
    restarted = RealAgent(_deps(), checkpointer=saver)
    _assert_continued(_run(restarted, "conv-restart-mem", LATER))


def test_without_a_shared_checkpointer_a_restart_forgets_everything(monkeypatch):
    """The old behaviour, kept as a check that the test above really tests something."""
    _patch_llm(monkeypatch)
    _run(RealAgent(_deps()), "conv-restart-old", FIRST)
    fresh = RealAgent(_deps()).run_turn("conv-restart-old", LATER[0][0])
    assert not fresh.lead_state.slots.down_payment_available_egp.confirmed


@pytest.mark.skipif(not os.getenv("DATABASE_URL"),
                    reason="needs DATABASE_URL (Postgres) for the checkpoint tables")
def test_restart_with_postgres_checkpoints_keeps_confirmed_slots(monkeypatch):
    import psycopg

    _patch_llm(monkeypatch)
    url = os.environ["DATABASE_URL"]
    conv = f"conv-restart-{uuid.uuid4().hex[:8]}"
    try:
        _run(RealAgent(_deps(), checkpointer=build_checkpointer(url)), conv, FIRST)
        # A new process: new agent, new connection pool, nothing shared in memory.
        restarted = RealAgent(_deps(), checkpointer=build_checkpointer(url))
        _assert_continued(_run(restarted, conv, LATER))
    finally:
        with psycopg.connect(url.replace("postgresql+psycopg://", "postgresql://"),
                             autocommit=True) as conn:
            for table in ("checkpoint_writes", "checkpoint_blobs", "checkpoints"):
                conn.execute(f"DELETE FROM {table} WHERE thread_id = %s", (conv,))
