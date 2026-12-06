"""Unit cards in chat (round 3, bugs 2-4).

* every card has an affordability result: "unknown" (with flags) is a result, not null;
* listings with no plan, or a plan that cannot be computed, still get a card;
* cards are rebuilt from the listing ids saved with each AI message, so a reload
  (GET /conversations/mine and /{id}) shows them again.
"""

import os
import uuid
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from app.api.v1.conversations import FLAG_PLAN_NOT_PUBLISHED, build_unit_cards
from app.contracts import ChatMessage, Listing, Mode, PaymentPlan, Slot, Slots
from app.core.auth import get_current_user
from app.core.db import get_session
from app.finance.service import RealFinance
from app.main import app
from app.services.conversation_store import get_conversation_store
from app.services.registry import get_finance, get_listing_repo

CUSTOMER = Slots(
    areas=Slot(value=["sheikh_zayed"], confirmed=True),
    down_payment_available_egp=Slot(value=2_000_000, confirmed=True),
    monthly_capacity_egp=Slot(value=40_000, confirmed=True),
)


def _listing(listing_id: str, price: float = 5_000_000) -> Listing:
    return Listing(listing_id=listing_id, source_url="https://example.test/u",
                   collected_at=datetime.now(UTC), collected_by="fixture", area="sheikh_zayed",
                   developer="dev", price_egp=price, area_sqm=120)


def _plan(plan_id: str, pct: float | None, years: int = 8, delivery_pct: float | None = 0) -> PaymentPlan:
    return PaymentPlan(plan_id=plan_id, down_payment_pct=pct,
                       down_payment_source="pct" if pct is not None else None,
                       years=years, frequency="monthly",
                       delivery_payment_pct=delivery_pct, delivery_month=36)


class Repo:
    def __init__(self):
        self.listings = {i: _listing(i) for i in ("SZ-001", "SZ-002", "SZ-003", "SZ-004")}
        self.plans = {
            "SZ-001": [_plan("p1", 10)],          # computable
            "SZ-002": [],                         # no plan at all
            "SZ-003": [_plan("p3", None)],        # down payment not published
            "SZ-004": [_plan("p4", 10, delivery_pct=None)],  # delivery payment unknown
        }

    def get(self, listing_id):
        return self.listings.get(listing_id)

    def plans_for(self, listing_id):
        return self.plans.get(listing_id, [])


def _cards(ids, slots=CUSTOMER):
    return {c.listing.listing_id: c for c in build_unit_cards(ids, slots, Repo(), RealFinance())}


def test_every_card_has_an_affordability_result():
    cards = _cards(["SZ-001", "SZ-002", "SZ-003", "SZ-004"])
    assert list(cards) == ["SZ-001", "SZ-002", "SZ-003", "SZ-004"]
    for card in cards.values():
        assert card.affordability is not None
        assert card.affordability.status in {"fit", "tight", "not_fit", "unknown"}


def test_listing_without_a_plan_is_unknown_with_flags():
    card = _cards(["SZ-002"])["SZ-002"]
    assert card.plan is None
    assert card.affordability.status == "unknown"
    assert card.affordability.flags == [FLAG_PLAN_NOT_PUBLISHED]
    assert card.affordability.missing_fields == ["payment_plan"]


def test_plan_without_published_down_payment_is_unknown():
    card = _cards(["SZ-003"])["SZ-003"]
    assert card.plan is None
    assert card.affordability.status == "unknown"
    assert "down_payment_pct" in card.affordability.missing_fields


def test_unknown_customer_inputs_give_unknown_not_null():
    card = _cards(["SZ-001"], slots=Slots())["SZ-001"]
    assert card.plan is not None
    assert card.affordability.status == "unknown"
    assert "monthly_capacity_egp" in card.affordability.missing_fields


def test_computable_plan_gets_a_real_status():
    card = _cards(["SZ-001"])["SZ-001"]
    assert card.affordability.status in {"fit", "tight", "not_fit"}
    assert card.affordability.listing_id == "SZ-001"


def test_match_keeps_incomplete_listings_as_unknown_after_fit(monkeypatch):
    from app.agent.nodes.match import match_node
    from app.contracts import LeadState, ListingPage

    repo = Repo()
    repo.search = lambda q, limit=12, offset=0: ListingPage(
        items=list(repo.listings.values()), total=4, limit=limit, offset=offset)
    state = match_node({"lead_state": LeadState(conversation_id="c", lead_id="l", slots=CUSTOMER)},
                       deps=SimpleNamespace(repo=repo, finance=RealFinance()))
    ids = state["card_listing_ids"]
    assert len(ids) == 3  # up to three cards, not just the one computable listing
    assert "SZ-002" in ids or "SZ-003" in ids  # incomplete plans still shown


# ------------------------------------------------------------------ reload

class _Store:
    def messages(self, conversation_id, after=None):
        now = datetime.now(UTC)
        return [ChatMessage(message_id="m1", role="user", text="عايز في زايد", created_at=now),
                ChatMessage(message_id="m2", role="ai", text="دي وحدات", created_at=now)]

    def card_listing_ids(self, conversation_id):
        return {"m2": ["SZ-001", "SZ-002"]}

    def get_mode(self, conversation_id):
        return Mode.AI_ACTIVE


@pytest.fixture
def client():
    db = MagicMock()
    db.execute.return_value.fetchone.return_value = SimpleNamespace(
        conversation_id="conv_1", user_id="usr_1", slots=CUSTOMER.model_dump(mode="json"))
    app.dependency_overrides[get_session] = lambda: db
    app.dependency_overrides[get_conversation_store] = lambda: _Store()
    app.dependency_overrides[get_listing_repo] = lambda: Repo()
    app.dependency_overrides[get_finance] = lambda: RealFinance()
    app.dependency_overrides[get_current_user] = lambda: {"user_id": "usr_1", "role": "customer"}
    yield TestClient(app)
    app.dependency_overrides.clear()


@pytest.mark.parametrize("path", ["/api/v1/conversations/mine", "/api/v1/conversations/conv_1"])
def test_reload_rebuilds_the_cards_of_each_ai_message(client, path):
    res = client.get(path)
    assert res.status_code == 200, res.text
    user, ai = res.json()["messages"]
    assert user["cards"] == []
    assert [c["listing"]["listing_id"] for c in ai["cards"]] == ["SZ-001", "SZ-002"]
    assert all(c["affordability"] is not None for c in ai["cards"])


@pytest.mark.skipif(not os.getenv("DATABASE_URL"),
                    reason="needs DATABASE_URL (a Postgres migrated with alembic upgrade head)")
def test_real_store_returns_card_ids_per_message():
    from sqlalchemy import text

    from app.core.db import SessionLocal
    from app.services.conversation_store import RealConversationStore

    db = SessionLocal()
    user_id = f"usr_cards_{uuid.uuid4().hex[:8]}"
    try:
        db.execute(text("INSERT INTO users (user_id, email, name, password_hash, role) "
                        "VALUES (:u, :e, 'cards test', 'x', 'customer')"),
                   {"u": user_id, "e": f"{user_id}@example.test"})
        db.commit()
        store = RealConversationStore(db)
        conv = store.create(user_id)
        store.add_message(conv, "user", "عايز في زايد")
        ai = store.add_message(conv, "ai", "دي وحدات", ["SZ-001", "SZ-002"])
        store.add_message(conv, "ai", "تحب حاجة تانية؟", [])
        assert store.card_listing_ids(conv) == {ai.message_id: ["SZ-001", "SZ-002"]}
    finally:
        db.rollback()
        db.execute(text("DELETE FROM users WHERE user_id = :u"), {"u": user_id})
        db.commit()
        db.close()
