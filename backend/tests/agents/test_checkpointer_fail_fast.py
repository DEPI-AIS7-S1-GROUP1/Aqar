"""POST /messages hung forever after the Postgres checkpointer was added (manual test bug).

Cause: the agent was built inside the first chat request. Its checkpoint setup runs
CREATE INDEX CONCURRENTLY, which waits for every open transaction, and the request's own
DB session was still in one (the auth lookup), waiting for the agent. Nothing errored.

Now: setup runs at startup on its own connection with a lock timeout, the request ends its
transaction before the agent call, the pool has a timeout, and a turn has a time limit.
"""

import logging
import os
import time
import uuid
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient
from langgraph.checkpoint.memory import InMemorySaver

from app.agent import graph
from app.agent.graph import build_checkpointer, checkpointer_kind
from app.agent.nodes.guard import NEUTRAL_FALLBACK
from app.contracts import ChatMessage, LeadState, Mode
from app.core.auth import get_current_user
from app.core.db import get_session
from app.main import app
from app.services.conversation_store import get_conversation_store
from app.services.interfaces import AgentTurn
from app.services.registry import get_agent, get_finance, get_listing_repo

UNREACHABLE = "postgresql://nobody:nothing@127.0.0.1:1/none"


# ------------------------------------------------------------------ AGENT_CHECKPOINTER

@pytest.mark.parametrize(("switch", "url", "kind"), [
    ("", UNREACHABLE, "postgres"),          # default with a DATABASE_URL
    ("postgres", UNREACHABLE, "postgres"),
    ("memory", UNREACHABLE, "memory"),      # demo-day fallback
    ("MEMORY", UNREACHABLE, "memory"),
    ("", "", "memory"),                     # no DATABASE_URL
    ("postgres", "", "memory"),             # asked for postgres, nothing to connect to
    ("redis", UNREACHABLE, "postgres"),     # unknown value: default
])
def test_agent_checkpointer_switch(monkeypatch, switch, url, kind):
    monkeypatch.setenv("AGENT_CHECKPOINTER", switch)
    assert checkpointer_kind(url) == kind


def test_memory_switch_never_connects(monkeypatch):
    monkeypatch.setenv("AGENT_CHECKPOINTER", "memory")
    monkeypatch.setattr(graph, "_setup_checkpoint_tables",
                        lambda _c: (_ for _ in ()).throw(AssertionError("connected")))
    assert isinstance(build_checkpointer(UNREACHABLE), InMemorySaver)


def test_unreachable_database_falls_back_to_memory_quickly(monkeypatch, caplog):
    monkeypatch.delenv("AGENT_CHECKPOINTER", raising=False)
    caplog.set_level(logging.WARNING, logger="app.agent.graph")
    started = time.perf_counter()
    saver = build_checkpointer(UNREACHABLE)
    assert isinstance(saver, InMemorySaver)
    assert time.perf_counter() - started < graph.CHECKPOINT_POOL_TIMEOUT_S + 5
    assert "postgres unavailable" in caplog.text
    assert "nobody" not in caplog.text and "127.0.0.1:1" not in caplog.text  # no conninfo


# ------------------------------------------------------------------ the request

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
def chat(monkeypatch):
    calls = []
    db = MagicMock()
    db.execute.return_value.fetchone.return_value = SimpleNamespace(
        user_id="usr_t", version=0, mode=Mode.AI_ACTIVE.value, slots=None)
    db.commit.side_effect = lambda: calls.append("commit")
    agent = MagicMock()
    app.dependency_overrides.update({
        get_session: lambda: db,
        get_conversation_store: Store,
        get_agent: lambda: agent,
        get_listing_repo: lambda: MagicMock(),
        get_finance: lambda: MagicMock(),
        get_current_user: lambda: {"user_id": "usr_t", "role": "customer"},
    })
    yield TestClient(app), agent, calls
    app.dependency_overrides.clear()


def _turn(text="تمام"):
    turn = AgentTurn()
    turn.reply_text, turn.card_listing_ids, turn.sources = text, [], None
    turn.mode = Mode.AI_ACTIVE
    turn.lead_state = LeadState(conversation_id="conv_t", lead_id="lead_t")
    return turn


def test_the_request_ends_its_transaction_before_the_agent_runs(chat):
    client, agent, calls = chat
    agent.run_turn.side_effect = lambda *_a: calls.append("agent") or _turn()
    assert client.post("/api/v1/conversations/conv_t/messages",
                       json={"text": "عايز شقة"}).status_code == 200
    assert calls.index("commit") < calls.index("agent")


def test_a_slow_turn_returns_the_fallback_instead_of_hanging(chat, monkeypatch, caplog):
    client, agent, _ = chat
    monkeypatch.setenv("AGENT_TURN_TIMEOUT_S", "0.3")
    agent.run_turn.side_effect = lambda *_a: time.sleep(3) or _turn("late")
    caplog.set_level(logging.WARNING, logger="app.api.v1.conversations")

    started = time.perf_counter()
    res = client.post("/api/v1/conversations/conv_t/messages",
                      json={"text": "عايز شقة في زايد"})
    assert time.perf_counter() - started < 2.5
    assert res.status_code == 200
    body = res.json()
    assert body["messages"][-1]["role"] == "ai"
    assert body["messages"][-1]["text"] == NEUTRAL_FALLBACK
    lines = [r.getMessage() for r in caplog.records if "timed out" in r.getMessage()]
    assert lines == ["agent turn timed out after 0s conversation=conv_t"]
    assert "زايد" not in caplog.text  # no user text in the log


def test_agent_errors_still_propagate_as_before(chat):
    client, agent, _ = chat

    class LLMRateLimitError(Exception):
        pass

    agent.run_turn.side_effect = LLMRateLimitError()
    res = client.post("/api/v1/conversations/conv_t/messages", json={"text": "x"})
    assert res.status_code == 200
    assert res.json()["messages"][-1]["text"] == "try again in a moment"


# ------------------------------------------------------------------ the deadlock, live

@pytest.mark.skipif(not os.getenv("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")
def test_setup_next_to_an_open_transaction_fails_fast_not_forever(monkeypatch):
    """The exact hang: a session in a transaction holding a snapshot, then setup() on
    fresh tables. Before: waited forever. Now: lock timeout -> memory, then postgres once
    the transaction ends."""
    import psycopg

    monkeypatch.delenv("AGENT_CHECKPOINTER", raising=False)
    monkeypatch.setattr(graph, "_SETUP_LOCK_TIMEOUT", "1s")
    base = graph._plain_postgres_url(os.environ["DATABASE_URL"])
    schema = f"cp_hang_{uuid.uuid4().hex[:8]}"
    url = f"{base}{'&' if '?' in base else '?'}options=-csearch_path%3D{schema}"
    with psycopg.connect(base, autocommit=True) as admin:
        admin.execute(f"CREATE SCHEMA {schema}")
    try:
        with psycopg.connect(base) as request_session:
            request_session.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
            request_session.execute("SELECT 1").fetchone()  # snapshot held, like the request
            started = time.perf_counter()
            saver = build_checkpointer(url)
            assert isinstance(saver, InMemorySaver)
            assert time.perf_counter() - started < 15
            request_session.rollback()
        saver = build_checkpointer(url)
        assert not isinstance(saver, InMemorySaver)
        saver.conn.close()
    finally:
        with psycopg.connect(base, autocommit=True) as admin:
            admin.execute(f"DROP SCHEMA {schema} CASCADE")
