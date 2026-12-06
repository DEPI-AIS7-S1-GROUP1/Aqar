"""S2-M5-05 broker endpoints, with the in-memory repo (no database, no real AI).

Auth, the conversation store and the agent are replaced through dependency overrides.
All data is synthetic: no names, no phones.
"""

from datetime import UTC, datetime
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient

from app.api.v1.broker import broker_only
from app.contracts import Band, ChatMessage, LeadBrief, LeadSummary, Mode
from app.main import app
from app.services.broker_leads import FakeBrokerLeadRepo, get_broker_lead_repo
from app.services.registry import get_agent, get_conversation_store

BROKER = {"user_id": "broker_1", "email": "b@example.test", "role": "broker"}


def _lead(n: int, score: int, band: Band, mode: Mode, minute: int = 0) -> LeadSummary:
    return LeadSummary(
        lead_id=f"lead_{n}", conversation_id=f"conv_{n}", score=score, band=band, mode=mode,
        main_interest=None,
        last_message_at=datetime(2026, 12, 1, 10, minute, tzinfo=UTC))


@pytest.fixture
def env():
    leads = [
        _lead(1, 40, Band.WARM, Mode.AI_ACTIVE),
        _lead(2, 85, Band.HOT, Mode.HANDOFF_PENDING),
        _lead(3, 72, Band.HOT, Mode.AI_ACTIVE),
        _lead(4, 10, Band.COLD, Mode.AI_ACTIVE),
        _lead(5, 72, Band.HOT, Mode.AI_ACTIVE, minute=30),   # same score, newer message
    ]
    briefs = {"lead_2": LeadBrief(lead_id="lead_2", trigger="human_request",
                                  band=Band.HOT, score=85)}
    repo = FakeBrokerLeadRepo(leads, briefs)
    agent, store = Mock(), Mock()
    store.add_message.side_effect = lambda cid, role, text, cards=None: ChatMessage(
        message_id="msg_1", role=role, text=text,
        created_at=datetime.now(UTC))
    app.dependency_overrides[broker_only] = lambda: BROKER
    app.dependency_overrides[get_broker_lead_repo] = lambda: repo
    app.dependency_overrides[get_agent] = lambda: agent
    app.dependency_overrides[get_conversation_store] = lambda: store
    yield TestClient(app, raise_server_exceptions=False), repo, agent, store
    app.dependency_overrides.clear()


def test_list_is_sorted_by_score_and_filters_by_band(env):
    client, *_ = env
    body = client.get("/api/v1/broker/leads").json()
    assert [x["lead_id"] for x in body] == ["lead_2", "lead_5", "lead_3", "lead_1", "lead_4"]
    assert set(body[0]) == {"lead_id", "conversation_id", "score", "band", "mode",
                            "main_interest", "last_message_at",
                            "customer_name", "customer_phone"}  # contracts-v2.2
    assert body[0]["main_interest"] is None  # unknown stays null, never ""
    assert body[0]["customer_phone"] is None

    hot = client.get("/api/v1/broker/leads", params={"band": "hot"}).json()
    assert [x["lead_id"] for x in hot] == ["lead_2", "lead_5", "lead_3"]
    assert client.get("/api/v1/broker/leads", params={"band": "lukewarm"}).status_code == 422


def test_lead_brief_and_404_envelope(env):
    client, *_ = env
    ok = client.get("/api/v1/broker/leads/lead_2")
    assert ok.status_code == 200 and ok.json()["trigger"] == "human_request"

    missing = client.get("/api/v1/broker/leads/nope")
    assert missing.status_code == 404
    assert set(missing.json()["error"]) == {"code", "message", "request_id"}
    assert missing.json()["error"]["code"] == "not_found"

    # The lead exists but the AI has not handed it over yet: the broker still gets a
    # brief, built from the current lead state, so they can read it and take over.
    early = client.get("/api/v1/broker/leads/lead_1")
    assert early.status_code == 200
    assert early.json()["trigger"] == "in_progress"
    assert early.json()["score"] == 40 and early.json()["band"] == "warm"
    assert early.json()["summary_text"] is None  # nothing invented


def test_takeover_twice_returns_409(env):
    client, repo, agent, _ = env
    first = client.post("/api/v1/broker/leads/lead_2/takeover")
    assert first.status_code == 200 and first.json()["mode"] == "HUMAN_ACTIVE"
    assert repo.taken_by["lead_2"] == "broker_1"
    agent.resume_after_takeover.assert_called_once_with("conv_2", "broker_1")

    second = client.post("/api/v1/broker/leads/lead_2/takeover")
    assert second.status_code == 409
    assert second.json()["error"]["code"] == "conflict"
    agent.resume_after_takeover.assert_called_once()  # the loser did not call the agent


def test_takeover_from_ai_active_is_allowed_and_unknown_lead_is_404(env):
    client, *_ = env
    assert client.post("/api/v1/broker/leads/lead_1/takeover").status_code == 200
    assert client.post("/api/v1/broker/leads/nope/takeover").status_code == 404


def test_broker_message_rejected_in_ai_active_and_stored_in_human_active(env):
    client, _, _, store = env
    rejected = client.post("/api/v1/broker/leads/lead_1/messages", json={"text": "hi"})
    assert rejected.status_code == 409
    store.add_message.assert_not_called()

    client.post("/api/v1/broker/leads/lead_1/takeover")
    sent = client.post("/api/v1/broker/leads/lead_1/messages", json={"text": "hi"})
    assert sent.status_code == 201 and sent.json()["role"] == "broker"
    store.add_message.assert_called_once_with("conv_1", "broker", "hi")

    assert client.post("/api/v1/broker/leads/lead_1/messages",
                       json={"text": ""}).status_code == 422


def test_release_and_close_follow_the_state_machine(env):
    client, *_ = env
    assert client.post("/api/v1/broker/leads/lead_1/release").status_code == 409  # not taken
    client.post("/api/v1/broker/leads/lead_1/takeover")
    released = client.post("/api/v1/broker/leads/lead_1/release")
    assert released.status_code == 200 and released.json()["mode"] == "AI_ACTIVE"
    assert client.post("/api/v1/broker/leads/lead_1/messages",
                       json={"text": "hi"}).status_code == 409

    closed = client.post("/api/v1/broker/leads/lead_1/close")
    assert closed.status_code == 200 and closed.json()["mode"] == "CLOSED"
    for action in ("takeover", "release", "close"):
        assert client.post(f"/api/v1/broker/leads/lead_1/{action}").status_code == 409


def test_routes_need_a_broker_token():
    app.dependency_overrides.clear()
    client = TestClient(app, raise_server_exceptions=False)
    assert client.get("/api/v1/broker/leads").status_code in (401, 403)
    assert client.post("/api/v1/broker/leads/lead_1/takeover").status_code in (401, 403)
