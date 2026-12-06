"""GET /conversations/mine: one ConversationView (frontend myConversation), or 404."""

from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from app.contracts import ChatMessage, Mode
from app.core.auth import get_current_user
from app.core.db import get_session
from app.main import app
from app.services.conversation_store import get_conversation_store


class _Store:
    def messages(self, conversation_id, after=None):
        return [ChatMessage(message_id="m1", role="ai", text="أهلاً", created_at=datetime.now(UTC))]

    def get_mode(self, conversation_id):
        return Mode.AI_ACTIVE


@pytest.fixture
def client_for():
    def build(latest_row):
        db = MagicMock()
        db.execute.return_value.fetchone.return_value = latest_row
        app.dependency_overrides[get_session] = lambda: db
        app.dependency_overrides[get_conversation_store] = lambda: _Store()
        app.dependency_overrides[get_current_user] = lambda: {"user_id": "usr_1", "role": "customer"}
        return TestClient(app, raise_server_exceptions=False)

    yield build
    app.dependency_overrides.clear()


def test_new_customer_gets_404(client_for):
    res = client_for(None).get("/api/v1/conversations/mine")
    assert res.status_code == 404


def test_returns_latest_conversation_as_one_view(client_for):
    res = client_for(SimpleNamespace(conversation_id="conv_latest")).get("/api/v1/conversations/mine")
    assert res.status_code == 200, res.text
    body = res.json()
    assert isinstance(body, dict)
    assert body["conversation_id"] == "conv_latest"
    assert body["mode"] == "AI_ACTIVE"
    assert [m["message_id"] for m in body["messages"]] == ["m1"]
