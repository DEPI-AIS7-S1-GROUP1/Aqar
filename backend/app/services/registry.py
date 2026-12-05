"""Service registry for dependency injection.

Provides factory functions that return real or fake implementations based on environment variables.
Routers and nodes ALWAYS call get_xxx(), never import another member's module directly.
"""

from functools import lru_cache

from app.core.switches import use_real
from app.services.fakes import (
    FakeAgent,
    FakeConversationStore,
    FakeFinance,
    FakeLeadStore,
    FakeListingRepo,
    FakeRag,
)
from app.services.interfaces import (
    Agent,
    ConversationStore,
    Finance,
    LeadStore,
    ListingRepo,
    Rag,
)


def get_listing_repo() -> ListingRepo:
    if use_real("USE_REAL_LISTINGS"):
        from app.db.listing_repo import RealListingRepo

        return RealListingRepo()
    return FakeListingRepo()


def get_finance() -> Finance:
    """Get finance calculator implementation."""
    if use_real("USE_REAL_FINANCE"):
        from app.finance.service import RealFinance

        return RealFinance()
    return FakeFinance()


def get_rag() -> Rag:
    """Get RAG search implementation."""
    if use_real("USE_REAL_RAG"):
        from app.rag.search import get_rag as get_real_rag
        return get_real_rag()
    return FakeRag()


def get_conversation_store() -> ConversationStore:
    """Get conversation store implementation.
    
    Note: The real implementation is now available via dependency injection.
    Import get_conversation_store from app.services.conversation_store directly
    to get the real implementation with database session.
    """
    if use_real("USE_REAL_CONVERSATIONS"):
        from app.core.db import SessionLocal
        from app.services.conversation_store import RealConversationStore
        # For registry-based access, create a session
        # Note: Endpoints should use the dependency directly for proper session management
        db = SessionLocal()
        return RealConversationStore(db)
    return FakeConversationStore()


def get_lead_store() -> LeadStore:
    """Get lead store implementation (Postgres via DATABASE_URL when real)."""
    if use_real("USE_REAL_LEADS"):
        from app.db.lead_store import RealLeadStore

        return RealLeadStore()
    return FakeLeadStore()


@lru_cache(maxsize=1)
def _real_agent() -> Agent:
    # One instance per process: RealAgent keeps each conversation's graph state in
    # its checkpointer, so a new instance per request would forget every turn.
    from app.agent.graph import RealAgent

    return RealAgent()


def get_agent() -> Agent:
    """Get agent implementation."""
    if use_real("USE_REAL_AGENT"):
        return _real_agent()
    return FakeAgent()
