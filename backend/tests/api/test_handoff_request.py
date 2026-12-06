"""Handoff request: full reply, visible lead status, score bump (manual test bugs).

- The customer saw "هوصلك بمستشار من الفريق خلال..." literally.
- After "عايز أكلم حد من الفريق" the broker list still showed "الـ AI شغال" and Cold:
  conversations.mode (read by the list) was never set to HANDOFF_PENDING.
- After a takeover and a release, the agent stayed silent: its saved state was still
  HUMAN_ACTIVE.
"""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock

import pytest
from fastapi.testclient import TestClient

from app.agent.deps import AgentDeps
from app.agent.graph import RealAgent
from app.agent.nodes import ask, extract
from app.agent.nodes.guard import numbers_in
from app.agent.nodes.handoff import (
    CUSTOMER_HANDOFF_MESSAGE,
    HANDOFF_MESSAGE_ASK_CONTACT,
    HANDOFF_MESSAGE_WITH_PHONE,
)
from app.agent.nodes.score import calculate_score
from app.contracts import Band, ChatMessage, Intent, LeadState, LeadSummary, Mode
from app.core.auth import get_current_user
from app.core.db import get_session
from app.main import app
from app.services.broker_leads import FakeBrokerLeadRepo
from app.services.conversation_store import get_conversation_store
from app.services.fakes import FakeFinance, FakeLeadStore, FakeListingRepo, FakeRag
from app.services.interfaces import AgentTurn
from app.services.registry import get_agent, get_finance, get_listing_repo

ASK_FOR_HUMAN = "عايز أكلم حد من الفريق"


class RecordingLeadStore(FakeLeadStore):
    def __init__(self):
        self.states, self.briefs = [], []

    def upsert_from_state(self, state):
        self.states.append(state)

    def save_handoff(self, brief):
        self.briefs.append(brief)


# ------------------------------------------------------------------ reply text

@pytest.mark.parametrize("message", [HANDOFF_MESSAGE_WITH_PHONE, HANDOFF_MESSAGE_ASK_CONTACT])
def test_handoff_messages_are_complete_sentences_without_numbers(message):
    assert "..." not in message and "…" not in message
    assert message.rstrip().endswith((".", "؟"))
    assert numbers_in(message) == []
    assert "خلال" not in message  # no promised time


def test_without_contact_details_the_message_asks_for_a_contact_method():
    assert CUSTOMER_HANDOFF_MESSAGE == HANDOFF_MESSAGE_ASK_CONTACT
    assert "تحب يتواصل معاك إزاي" in HANDOFF_MESSAGE_ASK_CONTACT


# ------------------------------------------------------------------ score

def test_a_human_request_bumps_the_score_with_a_reason():
    state = LeadState(conversation_id="c", lead_id="l")
    plain = calculate_score(state)
    asked = calculate_score(state, Intent.HUMAN_REQUEST)
    assert asked.value == plain.value + 15
    assert "human request: +15" in asked.reasons


def test_the_bump_stays_after_the_handoff():
    state = LeadState(conversation_id="c", lead_id="l")
    state = state.model_copy(update={"handoff": state.handoff.model_copy(
        update={"trigger": "human_request"})})
    assert "human request: +15" in calculate_score(state, Intent.SEARCH).reasons


# ------------------------------------------------------------------ through the graph

def _agent(monkeypatch, store):
    monkeypatch.setattr(ask, "generate_question", ask._fallback_question)
    monkeypatch.setattr(extract, "chat", lambda *_a, **_k: {"tool_calls": [{
        "name": extract.TOOL_NAME, "arguments": {"intent": "human_request"}}]})
    return RealAgent(AgentDeps(repo=FakeListingRepo(), finance=FakeFinance(), rag=FakeRag(),
                               lead_store=store))


def test_human_request_hands_off_with_the_full_reply_and_score_reason(monkeypatch):
    store = RecordingLeadStore()
    turn = _agent(monkeypatch, store).run_turn("conv-human", ASK_FOR_HUMAN)
    assert turn.mode == Mode.HANDOFF_PENDING
    assert turn.reply_text == HANDOFF_MESSAGE_ASK_CONTACT
    assert "human request: +15" in turn.lead_state.score.reasons
    assert store.briefs[-1].trigger == "human_request"
    assert store.states[-1].mode == Mode.HANDOFF_PENDING


def test_takeover_then_release_gives_the_chat_back_to_the_ai(monkeypatch):
    agent = _agent(monkeypatch, FakeLeadStore())
    agent.run_turn("conv-release", ASK_FOR_HUMAN)
    assert agent.resume_after_takeover("conv-release", "broker_1").mode == Mode.HUMAN_ACTIVE
    assert agent.run_turn("conv-release", "لسه موجود؟").reply_text == ""  # broker owns it

    agent.release_to_ai("conv-release")
    monkeypatch.setattr(extract, "chat", lambda *_a, **_k: {"tool_calls": [{
        "name": extract.TOOL_NAME, "arguments": {"intent": "search"}}]})
    back = agent.run_turn("conv-release", "عايز شقة")
    assert back.mode == Mode.AI_ACTIVE
    assert back.reply_text  # the AI answers again
    assert "human request: +15" in back.lead_state.score.reasons  # bump kept


# ------------------------------------------------------------------ through the API

class Store:
    def __init__(self):
        self.rows, self.mode = [], Mode.AI_ACTIVE
        self.modes_set = []

    def add_message(self, conversation_id, role, text, card_listing_ids=None, sources=None):
        msg = ChatMessage(message_id=f"m{len(self.rows)}", role=role, text=text,
                          created_at=datetime.now(UTC))
        self.rows.append(msg)
        return msg

    def messages(self, conversation_id, after=None):
        return list(self.rows)

    def get_mode(self, conversation_id):
        return self.mode

    def set_mode(self, conversation_id, mode):
        self.mode = mode
        self.modes_set.append(mode)


def _client(phone_row):
    turn = AgentTurn()
    turn.reply_text, turn.card_listing_ids, turn.sources = HANDOFF_MESSAGE_ASK_CONTACT, [], None
    turn.mode = Mode.HANDOFF_PENDING
    turn.lead_state = LeadState(conversation_id="conv_h", lead_id="lead_h",
                                mode=Mode.HANDOFF_PENDING)
    agent = MagicMock()
    agent.run_turn.return_value = turn
    db = MagicMock()
    conv_row = SimpleNamespace(user_id="usr_h", version=0, mode=Mode.AI_ACTIVE.value)

    def execute(statement, params=None):
        result = MagicMock()
        result.fetchone.return_value = phone_row if "user_contacts" in str(statement) else conv_row
        return result

    db.execute.side_effect = execute
    store = Store()
    app.dependency_overrides.update({
        get_session: lambda: db,
        get_conversation_store: lambda: store,
        get_agent: lambda: agent,
        get_listing_repo: lambda: MagicMock(),
        get_finance: lambda: MagicMock(),
        get_current_user: lambda: {"user_id": "usr_h", "role": "customer"},
    })
    return TestClient(app), store


@pytest.fixture
def cleanup():
    yield
    app.dependency_overrides.clear()


@pytest.mark.parametrize(("phone_row", "expected"), [
    (None, HANDOFF_MESSAGE_ASK_CONTACT),            # no phone or no consent
    (SimpleNamespace(), HANDOFF_MESSAGE_WITH_PHONE),  # phone saved with consent
])
def test_api_marks_the_conversation_and_picks_the_wording(cleanup, phone_row, expected):
    client, store = _client(phone_row)
    res = client.post("/api/v1/conversations/conv_h/messages", json={"text": ASK_FOR_HUMAN})
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["mode"] == "HANDOFF_PENDING"
    assert body["messages"][-1]["text"] == expected
    assert store.modes_set == [Mode.HANDOFF_PENDING]  # the broker list reads this


# ------------------------------------------------------------------ broker list

def test_waiting_leads_are_listed_first_even_with_a_low_score():
    now = datetime(2026, 12, 1, tzinfo=UTC)
    leads = [
        LeadSummary(lead_id="hot", conversation_id="c1", score=90, band=Band.HOT,
                    mode=Mode.AI_ACTIVE, main_interest=None, last_message_at=now),
        LeadSummary(lead_id="asked", conversation_id="c2", score=15, band=Band.COLD,
                    mode=Mode.HANDOFF_PENDING, main_interest=None,
                    last_message_at=now - timedelta(hours=1)),
    ]
    assert [s.lead_id for s in FakeBrokerLeadRepo(leads).list_leads()] == ["asked", "hot"]


def test_broker_release_resets_the_agent():
    from app.api.v1.broker import broker_only
    from app.services.broker_leads import get_broker_lead_repo

    now = datetime(2026, 12, 1, tzinfo=UTC)
    repo = FakeBrokerLeadRepo([LeadSummary(
        lead_id="l1", conversation_id="c1", score=15, band=Band.COLD,
        mode=Mode.HANDOFF_PENDING, main_interest=None, last_message_at=now)])
    agent = Mock()
    app.dependency_overrides.update({
        broker_only: lambda: {"user_id": "broker_1", "role": "broker"},
        get_broker_lead_repo: lambda: repo,
        get_agent: lambda: agent,
    })
    try:
        client = TestClient(app)
        assert client.post("/api/v1/broker/leads/l1/takeover").status_code == 200
        released = client.post("/api/v1/broker/leads/l1/release")
        assert released.status_code == 200 and released.json()["mode"] == "AI_ACTIVE"
        agent.release_to_ai.assert_called_once_with("c1")
    finally:
        app.dependency_overrides.clear()
