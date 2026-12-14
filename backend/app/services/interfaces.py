"""Service interfaces for AqarAI.

Protocol classes define the contracts between modules.
Real implementations and fakes both implement these protocols.
"""

from typing import Protocol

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


class ListingRepo(Protocol):
    """Listing repository interface. Real: M3 app/db/listing_repo.py"""

    def search(self, q: SearchQuery, limit: int = 12, offset: int = 0) -> ListingPage:
        ...

    def get(self, listing_id: str) -> Listing | None:
        ...

    def plans_for(self, listing_id: str) -> list[PaymentPlan]:
        ...


class Finance(Protocol):
    """Finance calculator interface. Real: M5 app/finance/service.py"""

    def build_plan(
        self,
        listing: Listing,
        plan: PaymentPlan,
        annual_discount_rate_pct: float | None = None,
    ) -> PlanResult:
        ...

    def affordability(self, slots: Slots, plan: PlanResult) -> AffordabilityResult:
        ...


class RagHit:
    """RAG search result."""

    text: str
    doc_id: str
    source_url: str
    score: float


class Rag(Protocol):
    """RAG search interface. Real: M1 app/rag/search.py"""

    def search(
        self, query: str, k: int = 4, entity_id: str | None = None
    ) -> list[RagHit]:
        ...


class ConversationStore(Protocol):
    """Conversation storage interface. Real: M2 app/services/conversation_store.py"""

    def create(self, user_id: str) -> str:
        ...

    def add_message(
        self,
        conversation_id: str,
        role: MessageRole,
        text: str,
        card_listing_ids: list[str] | None = None,
        sources: list[SourceRef] | None = None,
    ) -> ChatMessage:
        ...

    def messages(
        self, conversation_id: str, after: str | None = None
    ) -> list[ChatMessage]:
        ...

    def get_mode(self, conversation_id: str) -> Mode:
        ...

    def set_mode(self, conversation_id: str, mode: Mode) -> None:
        ...


class LeadStore(Protocol):
    """Lead storage interface. Real: M5 app/db/lead_store.py"""

    def upsert_from_state(self, state: LeadState) -> None:
        ...

    def add_event(self, lead_id: str, delta: int, reason: str) -> None:
        ...

    def save_handoff(self, brief: LeadBrief) -> None:
        ...


class AgentTurn:
    """Agent turn result."""

    reply_text: str
    card_listing_ids: list[str]
    # contracts-v2.1: chips for a RAG answer; None when the reply used no sources.
    sources: list[SourceRef] | None = None
    # contracts-v2.4: quick-reply chips for this reply; None = no chips.
    quick_replies: list[str] | None = None
    mode: Mode
    lead_state: LeadState


class Agent(Protocol):
    """Agent interface. Real: M4 app/agent/graph.py"""

    def run_turn(self, conversation_id: str, text: str) -> AgentTurn:
        ...

    def resume_after_takeover(self, conversation_id: str, broker_id: str) -> None:
        ...

    def release_to_ai(self, conversation_id: str) -> None:
        """A broker gave the chat back: the agent answers the next turn again."""
        ...
