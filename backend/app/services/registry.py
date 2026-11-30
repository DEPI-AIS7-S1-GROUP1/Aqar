"""Service registry for dependency injection.

Provides factory functions that return real or fake implementations based on environment variables.
Routers and nodes ALWAYS call get_xxx(), never import another member's module directly.
"""

import os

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
    """Get listing repository implementation."""
    if os.getenv("USE_REAL_LISTINGS") == "1":
        # Real implementation would be imported here
        # from app.db.listing_repo import RealListingRepo
        # return RealListingRepo()
        raise NotImplementedError("Real ListingRepo not yet implemented")
    return FakeListingRepo()


def get_finance() -> Finance:
    """Get finance calculator implementation."""
    if os.getenv("USE_REAL_FINANCE") == "1":
        # Real implementation would be imported here
        # from app.finance.service import RealFinance
        # return RealFinance()
        raise NotImplementedError("Real Finance not yet implemented")
    return FakeFinance()


def get_rag() -> Rag:
    """Get RAG search implementation."""
    if os.getenv("USE_REAL_RAG") == "1":
        # Real implementation would be imported here
        # from app.rag.search import RealRag
        # return RealRag()
        raise NotImplementedError("Real Rag not yet implemented")
    return FakeRag()


def get_conversation_store() -> ConversationStore:
    """Get conversation store implementation.
    
    Note: The real implementation is now available via dependency injection.
    Import get_conversation_store from app.services.conversation_store directly
    to get the real implementation with database session.
    """
    if os.getenv("USE_REAL_CONVERSATIONS") == "1":
        from app.services.conversation_store import RealConversationStore
        from app.core.db import SessionLocal
        # For registry-based access, create a session
        # Note: Endpoints should use the dependency directly for proper session management
        db = SessionLocal()
        return RealConversationStore(db)
    return FakeConversationStore()


def get_lead_store() -> LeadStore:
    """Get lead store implementation."""
    if os.getenv("USE_REAL_LEADS") == "1":
        # Real implementation would be imported here
        # from app.db.lead_store import RealLeadStore
        # return RealLeadStore()
        raise NotImplementedError("Real LeadStore not yet implemented")
    return FakeLeadStore()


def get_agent() -> Agent:
    """Get agent implementation."""
    if os.getenv("USE_REAL_AGENT") == "1":
        # Real implementation would be imported here
        # from app.agent.graph import RealAgent
        # return RealAgent()
        raise NotImplementedError("Real Agent not yet implemented")
    return FakeAgent()
