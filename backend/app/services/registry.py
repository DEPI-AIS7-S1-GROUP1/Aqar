"""Service registry for dependency injection.

Provides factory functions that return real or fake implementations based on environment variables.
Routers and nodes ALWAYS call get_xxx(), never import another member's module directly.
"""

import threading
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


_AGENT_LOCK = threading.Lock()


@lru_cache(maxsize=1)
def _build_real_agent() -> Agent:
    from app.agent.graph import RealAgent, build_checkpointer

    return RealAgent(checkpointer=build_checkpointer())


def _real_agent() -> Agent:
    # One instance per process, built once even when two requests arrive together.
    # Each conversation's graph state is in the checkpointer (see build_checkpointer).
    with _AGENT_LOCK:
        return _build_real_agent()


_real_agent.cache_clear = _build_real_agent.cache_clear  # type: ignore[attr-defined]


def warm_up_agent() -> None:
    """Build the real agent at startup, before any request holds a DB transaction.

    Building it inside the first chat request ran the checkpoint table setup while that
    request's DB session had an open transaction: CREATE INDEX CONCURRENTLY waited for
    it forever and POST /messages hung.
    """
    if use_real("USE_REAL_AGENT"):
        _real_agent()


def get_agent() -> Agent:
    """Get agent implementation."""
    if use_real("USE_REAL_AGENT"):
        return _real_agent()
    return FakeAgent()
