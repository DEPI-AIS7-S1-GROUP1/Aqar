"""Cached service dependencies used by agent graph nodes."""

from dataclasses import dataclass
from functools import lru_cache

from app.services import registry
from app.services.interfaces import Finance, LeadStore, ListingRepo, Rag


@dataclass(frozen=True)
class AgentDeps:
    """The services available to an agent turn."""

    repo: ListingRepo
    finance: Finance
    rag: Rag
    lead_store: LeadStore


@lru_cache(maxsize=1)
def get_deps() -> AgentDeps:
    """Build agent dependencies once using the service registry."""
    return AgentDeps(
        repo=registry.get_listing_repo(),
        finance=registry.get_finance(),
        rag=registry.get_rag(),
        lead_store=registry.get_lead_store(),
    )
