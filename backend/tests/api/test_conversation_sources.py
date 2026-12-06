"""contracts-v2.1: AI messages carry ``sources`` from the agent to the API response."""

import os
import uuid
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from app.contracts import ChatMessage, LeadState, Mode, SourceRef
from app.core.auth import get_current_user
from app.core.db import get_session
from app.main import app
from app.services.conversation_store import (
    RealConversationStore,
    get_conversation_store,
)
from app.services.interfaces import AgentTurn
from app.services.registry import get_agent, get_finance, get_listing_repo

SRC = SourceRef(title="سوديك (SODIC)", url="https://example.test/sodic")


# ------------------------------------------------------------------ contract JSON

def test_chat_message_json_matches_frontend_type():
    # frontend/lib/types.ts: sources?: SourceRef[] | null, SourceRef = { title, url }
    msg = ChatMessage(message_id="m1", role="ai", text="x",
                      created_at=datetime(2026, 12, 5, tzinfo=UTC), sources=[SRC])
    data = msg.model_dump(mode="json")
    assert data["sources"] == [{"title": "سوديك (SODIC)", "url": "https://example.test/sodic"}]


def test_chat_message_sources_default_to_null():
    msg = ChatMessage(message_id="m1", role="user", text="x",
                      created_at=datetime(2026, 12, 5, tzinfo=UTC))
    assert msg.model_dump(mode="json")["sources"] is None


# ------------------------------------------------------------------ endpoint

class MemoryStore:
    """Just enough ConversationStore for POST /conversations/{id}/messages."""

    def __init__(self):
        self.rows: list[ChatMessage] = []

    def add_message(self, conversation_id, role, text, card_listing_ids=None, sources=None):
        msg = ChatMessage(message_id=f"m{len(self.rows)}", role=role, text=text,
                          created_at=datetime.now(UTC), sources=sources or None)
        self.rows.append(msg)
        return msg

    def messages(self, conversation_id, after=None):
        return list(self.rows)

    def get_mode(self, conversation_id):
        return Mode.AI_ACTIVE


def _fake_db(user_id: str):
    """Answers the three SELECTs send_message runs: owner, version, mode+version."""
    db = MagicMock()
    db.execute.return_value.fetchone.return_value = SimpleNamespace(
        user_id=user_id, version=0, mode=Mode.AI_ACTIVE.value)
    return db


@pytest.fixture
def client_with():
    store = MemoryStore()

    def build(sources):
        turn = AgentTurn()
        turn.reply_text = "سوديك مطور معروف."
        turn.card_listing_ids = []
        turn.sources = sources
        turn.mode = Mode.AI_ACTIVE
        turn.lead_state = LeadState(conversation_id="conv_s", lead_id="lead_s")
        agent = MagicMock()
        agent.run_turn.return_value = turn
        app.dependency_overrides[get_session] = lambda: _fake_db("usr_s")
        app.dependency_overrides[get_conversation_store] = lambda: store
        app.dependency_overrides[get_agent] = lambda: agent
        app.dependency_overrides[get_listing_repo] = lambda: MagicMock()
        app.dependency_overrides[get_finance] = lambda: MagicMock()
        # require_role("customer") reads the user from get_current_user.
        app.dependency_overrides[get_current_user] = lambda: {"user_id": "usr_s", "role": "customer"}
        return TestClient(app), {}

    yield build
    app.dependency_overrides.clear()


def test_ai_message_returns_sources(client_with):
    client, headers = client_with([SRC])
    res = client.post("/api/v1/conversations/conv_s/messages", json={"text": "سوديك كويسة؟"},
                      headers=headers)
    assert res.status_code == 200, res.text
    ai = res.json()["messages"][-1]
    assert ai["role"] == "ai"
    assert ai["sources"] == [{"title": "سوديك (SODIC)", "url": "https://example.test/sodic"}]
    user = res.json()["messages"][0]
    assert user["role"] == "user" and user["sources"] is None


def test_ai_message_without_sources_returns_null(client_with):
    client, headers = client_with(None)
    res = client.post("/api/v1/conversations/conv_s/messages", json={"text": "عايز شقة"},
                      headers=headers)
    assert res.status_code == 200, res.text
    assert res.json()["messages"][-1]["sources"] is None


# ------------------------------------------------------------------ real store (Postgres)

needs_db = pytest.mark.skipif(
    not os.getenv("DATABASE_URL"),
    reason="needs DATABASE_URL (a Postgres migrated with alembic upgrade head)",
)


@needs_db
def test_real_store_round_trips_sources():
    from sqlalchemy import text

    from app.core.db import SessionLocal

    db = SessionLocal()
    user_id = f"usr_src_{uuid.uuid4().hex[:8]}"
    try:
        db.execute(text("INSERT INTO users (user_id, email, name, password_hash, role) "
                        "VALUES (:u, :e, 'src test', 'x', 'customer')"),
                   {"u": user_id, "e": f"{user_id}@example.test"})
        db.commit()
        store = RealConversationStore(db)
        conv = store.create(user_id)
        store.add_message(conv, "user", "سوديك كويسة؟")
        added = store.add_message(conv, "ai", "سوديك مطور معروف.", None, sources=[SRC])
        assert added.sources == [SRC]

        user_msg, ai_msg = store.messages(conv)
        assert user_msg.sources is None
        assert ai_msg.sources == [SRC]
    finally:
        db.rollback()
        db.execute(text("DELETE FROM users WHERE user_id = :u"), {"u": user_id})
        db.commit()
        db.close()
