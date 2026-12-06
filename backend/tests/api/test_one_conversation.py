"""A new customer gets exactly one conversation (manual test bug: two after signup).

React ran the chat page's mount effect twice: both runs got 404 from /mine and both
called POST /conversations. The page now shares one load, and the API reuses the
customer's open conversation, under a per-user lock for calls that arrive together.
"""

import os
import threading
import uuid
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient

from app.contracts import ChatMessage, Mode
from app.core.auth import get_current_user
from app.main import app
from app.services.conversation_store import get_conversation_store


class Store:
    def __init__(self, existing=None):
        self.existing, self.greetings = existing, 0

    def get_or_create(self, user_id):
        return (self.existing, False) if self.existing else ("conv_new", True)

    def add_message(self, conversation_id, role, text, card_listing_ids=None, sources=None):
        self.greetings += 1
        return ChatMessage(message_id="m1", role=role, text=text, created_at=datetime.now(UTC))

    def messages(self, conversation_id, after=None):
        return []

    def get_mode(self, conversation_id):
        return Mode.AI_ACTIVE


@pytest.fixture
def post():
    def run(store):
        app.dependency_overrides[get_conversation_store] = lambda: store
        app.dependency_overrides[get_current_user] = lambda: {"user_id": "u1", "role": "customer"}
        try:
            return TestClient(app).post("/api/v1/conversations")
        finally:
            app.dependency_overrides.clear()
    return run


def test_first_post_creates_with_a_greeting(post):
    store = Store()
    res = post(store)
    assert res.status_code == 201 and res.json()["conversation_id"] == "conv_new"
    assert store.greetings == 1


def test_second_post_reuses_the_open_conversation(post):
    store = Store(existing="conv_old")
    res = post(store)
    assert res.status_code == 200 and res.json()["conversation_id"] == "conv_old"
    assert store.greetings == 0  # no second greeting


@pytest.mark.skipif(not os.getenv("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")
def test_two_posts_at_the_same_time_create_one_conversation():
    import sqlalchemy as sa
    from sqlalchemy.orm import Session

    from app.services.conversation_store import RealConversationStore

    url = os.environ["DATABASE_URL"]
    if url.startswith("postgresql://"):
        url = "postgresql+psycopg://" + url[len("postgresql://"):]
    engine = sa.create_engine(url)
    user_id = f"usr_once_{uuid.uuid4().hex[:8]}"
    with engine.begin() as conn:
        conn.execute(sa.text("INSERT INTO users (user_id, email, name, password_hash, role) "
                             "VALUES (:u, :e, 'Once', 'x', 'customer')"),
                     {"u": user_id, "e": f"{user_id}@example.com"})
    results, barrier = [], threading.Barrier(2)

    def call():
        with Session(engine) as db:
            barrier.wait()
            results.append(RealConversationStore(db).get_or_create(user_id))

    try:
        threads = [threading.Thread(target=call) for _ in range(2)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(30)
        assert len(results) == 2
        assert results[0][0] == results[1][0]
        assert sorted(created for _, created in results) == [False, True]
        with engine.connect() as conn:
            count = conn.execute(sa.text("SELECT count(*) FROM conversations WHERE user_id = :u"),
                                 {"u": user_id}).scalar_one()
        assert count == 1
    finally:
        with engine.begin() as conn:
            conn.execute(sa.text("DELETE FROM conversations WHERE user_id = :u"), {"u": user_id})
            conn.execute(sa.text("DELETE FROM users WHERE user_id = :u"), {"u": user_id})
        engine.dispose()
