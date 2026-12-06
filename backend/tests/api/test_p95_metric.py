"""p95 reply time reaches the broker dashboard (manual test bug: always "غير متوفر").

Cause: recent FastAPI keeps included routers nested, so the middleware's route lookup
over ``app.routes`` never found the full template. Durations were stored under the raw
path ("/api/v1/conversations/conv_x/messages") and app/core/metrics.py, which reads
"/api/v1/conversations/{conversation_id}/messages", found nothing.
"""

from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from app.api.v1.broker import broker_only
from app.contracts import ChatMessage, LeadState, Mode
from app.core.auth import get_current_user
from app.core.db import get_session
from app.core.metrics import CHAT_REPLY_ROUTE
from app.core.middleware import UNMATCHED_ROUTE, get_duration_store
from app.main import app
from app.services.analytics import FakeAnalyticsRepo, clear_cache, get_analytics_repo
from app.services.conversation_store import get_conversation_store
from app.services.interfaces import AgentTurn
from app.services.registry import get_agent, get_finance, get_listing_repo


class Store:
    def __init__(self):
        self.rows = []

    def add_message(self, conversation_id, role, text, card_listing_ids=None, sources=None):
        msg = ChatMessage(message_id=f"m{len(self.rows)}", role=role, text=text,
                          created_at=datetime.now(UTC))
        self.rows.append(msg)
        return msg

    def messages(self, conversation_id, after=None):
        return list(self.rows)

    def get_mode(self, conversation_id):
        return Mode.AI_ACTIVE


@pytest.fixture
def client():
    get_duration_store().clear()
    clear_cache()
    turn = AgentTurn()
    turn.reply_text, turn.card_listing_ids, turn.sources = "تمام", [], None
    turn.mode = Mode.AI_ACTIVE
    turn.lead_state = LeadState(conversation_id="conv_p95", lead_id="lead_p95")
    agent = MagicMock()
    agent.run_turn.return_value = turn
    db = MagicMock()
    db.execute.return_value.fetchone.return_value = SimpleNamespace(
        user_id="usr_p95", version=0, mode=Mode.AI_ACTIVE.value, slots=None)
    store = Store()
    app.dependency_overrides.update({
        get_session: lambda: db,
        get_conversation_store: lambda: store,
        get_agent: lambda: agent,
        get_listing_repo: lambda: MagicMock(),
        get_finance: lambda: MagicMock(),
        get_current_user: lambda: {"user_id": "usr_p95", "role": "customer"},
        broker_only: lambda: {"user_id": "broker_1", "role": "broker"},
        get_analytics_repo: lambda: FakeAnalyticsRepo(),
    })
    yield TestClient(app)
    app.dependency_overrides.clear()
    get_duration_store().clear()
    clear_cache()


def test_chat_turns_through_the_api_give_a_numeric_p95(client):
    for text in ("عايز شقة", "في زايد", "مقدم ٢ مليون"):
        res = client.post("/api/v1/conversations/conv_p95/messages", json={"text": text})
        assert res.status_code == 200, res.text

    # Recorded under the template, not the raw path with the conversation id.
    durations = get_duration_store().get_all()
    assert len(durations.get(CHAT_REPLY_ROUTE, [])) == 3
    assert "/api/v1/conversations/conv_p95/messages" not in durations

    body = client.get("/api/v1/broker/analytics").json()
    assert isinstance(body["p95_latency_ms"], (int, float))
    assert body["p95_latency_ms"] >= 0


def test_unknown_urls_do_not_grow_the_duration_store(client):
    for n in range(3):
        client.get(f"/api/v1/nothing-here-{n}")
    keys = set(get_duration_store().get_all())
    assert keys == {UNMATCHED_ROUTE}
