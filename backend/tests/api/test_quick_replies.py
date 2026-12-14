"""contracts-v2.4: the newest AI message carries the turn's quick-reply chips."""

from datetime import UTC, datetime
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from app.contracts import ChatMessage, LeadState, Mode
from app.core.auth import get_current_user
from app.core.db import get_session
from app.main import app
from app.services.conversation_store import get_conversation_store
from app.services.interfaces import AgentTurn
from app.services.registry import get_agent, get_finance, get_listing_repo
from tests.api.test_conversation_sources import MemoryStore, _fake_db

CHIPS = ["التجمع", "الشيخ زايد", "أكتوبر"]


def test_quick_replies_default_to_null():
    msg = ChatMessage(message_id="m1", role="ai", text="x", created_at=datetime.now(UTC))
    assert msg.model_dump(mode="json")["quick_replies"] is None


@pytest.fixture
def post():
    store = MemoryStore()

    def send(text, chips):
        turn = AgentTurn()
        turn.reply_text = "تحب تسكن في أنهي منطقة؟"
        turn.card_listing_ids = []
        turn.sources = None
        turn.quick_replies = chips
        turn.mode = Mode.AI_ACTIVE
        turn.lead_state = LeadState(conversation_id="conv_q", lead_id="lead_q")
        agent = MagicMock()
        agent.run_turn.return_value = turn
        app.dependency_overrides[get_session] = lambda: _fake_db("usr_q")
        app.dependency_overrides[get_conversation_store] = lambda: store
        app.dependency_overrides[get_agent] = lambda: agent
        app.dependency_overrides[get_listing_repo] = lambda: MagicMock()
        app.dependency_overrides[get_finance] = lambda: MagicMock()
        app.dependency_overrides[get_current_user] = lambda: {"user_id": "usr_q", "role": "customer"}
        res = TestClient(app).post("/api/v1/conversations/conv_q/messages", json={"text": text})
        assert res.status_code == 200, res.text
        return res.json()["messages"]

    yield send
    app.dependency_overrides.clear()


def test_newest_ai_message_has_the_chips(post):
    messages = post("عايز شقة", CHIPS)
    assert messages[-1]["role"] == "ai" and messages[-1]["quick_replies"] == CHIPS
    assert messages[0]["quick_replies"] is None


def test_only_the_newest_reply_keeps_chips(post):
    post("عايز شقة", CHIPS)
    messages = post("التجمع", None)
    assert all(m["quick_replies"] is None for m in messages)
