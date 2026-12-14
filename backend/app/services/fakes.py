"""Fake service implementations for testing and development.

Each fake reads from frontend/mocks/*.json and returns fixed data.
"""

import json
from datetime import UTC, datetime
from pathlib import Path

from app.contracts import (
    AffordabilityResult,
    ChatMessage,
    LeadBrief,
    LeadState,
    Listing,
    ListingPage,
    MessageRole,
    Mode,
    PaymentPlan,
    PlanResult,
    SearchQuery,
    Slots,
    SourceRef,
)

MOCKS_DIR = Path(__file__).parent.parent.parent.parent / "frontend" / "mocks"


class FakeListingRepo:
    """Fake listing repository reading from frontend/mocks/listings_page.json"""

    def __init__(self):
        self._data = self._load_listings()

    def _load_listings(self) -> list[Listing]:
        """Load listings from mock file."""
        path = MOCKS_DIR / "listings_page.json"
        if not path.exists():
            return []
        data = json.loads(path.read_text(encoding="utf-8"))
        return [Listing(**item) for item in data.get("items", [])]

    def search(self, q: SearchQuery, limit: int = 12, offset: int = 0) -> ListingPage:
        """Filter listings by query parameters."""
        results = self._data

        # Apply filters
        if q.area:
            results = [r for r in results if r.area == q.area]
        if q.developer:
            results = [r for r in results if r.developer == q.developer]
        if q.min_price_egp:
            results = [r for r in results if r.price_egp >= q.min_price_egp]
        if q.max_price_egp:
            results = [r for r in results if r.price_egp <= q.max_price_egp]
        if q.frequency:
            results = [r for r in results if r.frequency == q.frequency]

        # Pagination
        total = len(results)
        paginated = results[offset : offset + limit]

        return ListingPage(items=paginated, total=total, limit=limit, offset=offset)

    def get(self, listing_id: str) -> Listing | None:
        """Get a single listing by ID."""
        for listing in self._data:
            if listing.listing_id == listing_id:
                return listing
        return None

    def plans_for(self, listing_id: str) -> list[PaymentPlan]:
        """Get payment plans for a listing."""
        # Mock: return empty list for now
        return []


class FakeFinance:
    """Fake finance calculator."""

    def build_plan(
        self,
        listing: Listing,
        plan: PaymentPlan,
        annual_discount_rate_pct: float | None = None,
    ) -> PlanResult:
        """Build a plan result (mock)."""
        raise NotImplementedError("FakeFinance.build_plan")

    def affordability(self, slots: Slots, plan: PlanResult) -> AffordabilityResult:
        """Check affordability (mock)."""
        raise NotImplementedError("FakeFinance.affordability")


class FakeRag:
    """Fake RAG search."""

    def search(self, query: str, k: int = 4, entity_id: str | None = None) -> list:
        """Mock RAG search."""
        return []


class FakeConversationStore:
    """Fake conversation store."""

    def create(self, user_id: str) -> str:
        """Create a new conversation."""
        return "fake-conversation-id"

    def get_or_create(self, user_id: str) -> tuple[str, bool]:
        """The fake keeps no conversations: always a new one."""
        return self.create(user_id), True

    def add_message(
        self,
        conversation_id: str,
        role: MessageRole,
        text: str,
        card_listing_ids: list[str] | None = None,
        sources: list[SourceRef] | None = None,
    ) -> ChatMessage:
        """Add a message."""
        return ChatMessage(
            message_id="fake-msg-id",
            role=role,
            text=text,
            created_at=datetime.now(UTC),
            cards=[],
            sources=sources or None,
        )

    def messages(
        self, conversation_id: str, after: str | None = None
    ) -> list[ChatMessage]:
        """Get messages."""
        return []

    def get_mode(self, conversation_id: str) -> Mode:
        """Get conversation mode."""
        return Mode.AI_ACTIVE

    def set_mode(self, conversation_id: str, mode: Mode) -> None:
        """Set conversation mode."""


class FakeLeadStore:
    """Fake lead store."""

    def upsert_from_state(self, state: LeadState) -> None:
        """Update lead from state."""

    def add_event(self, lead_id: str, delta: int, reason: str) -> None:
        """Add a scoring event."""

    def save_handoff(self, brief: LeadBrief) -> None:
        """Save handoff brief."""


class FakeAgent:
    """Fake agent."""

    def run_turn(self, conversation_id: str, text: str):
        """Run a conversation turn (mock)."""
        from app.contracts import LeadState
        from app.services.interfaces import AgentTurn
        
        # Return a minimal AgentTurn for testing
        turn = AgentTurn()
        turn.reply_text = "هذا رد تجريبي من الوكيل المزيف"
        turn.card_listing_ids = []
        turn.sources = None
        turn.mode = Mode.AI_ACTIVE
        turn.lead_state = LeadState(
            conversation_id=conversation_id,
            lead_id=f"lead_{conversation_id}",
            mode=Mode.AI_ACTIVE
        )
        return turn

    def resume_after_takeover(self, conversation_id: str, broker_id: str) -> None:
        """Resume after broker takeover."""

    def release_to_ai(self, conversation_id: str) -> None:
        """Nothing to reset: the fake keeps no per-conversation mode."""


class FakeListingRepoWithPlans(FakeListingRepo):
    """The mock listings with one developer plan each, built from the listing's own
    plan fields (down payment %, years, frequency). Used with RealFinance where a test
    or the feedback eval needs real down payments and installments."""

    def plans_for(self, listing_id: str) -> list[PaymentPlan]:
        listing = self.get(listing_id)
        if listing is None or listing.down_payment_pct is None or not listing.years:
            return []
        return [PaymentPlan(
            plan_id=f"plan-{listing_id}",
            down_payment_pct=listing.down_payment_pct,
            down_payment_source="pct",
            years=listing.years,
            frequency=listing.frequency or "monthly",
            delivery_payment_pct=listing.delivery_payment_pct or 0,
            delivery_month=24,
            maintenance_pct=listing.maintenance_pct,
        )]
