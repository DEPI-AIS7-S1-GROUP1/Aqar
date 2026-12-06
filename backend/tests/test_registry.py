"""Service registry: each USE_REAL_* switch picks the real class when on, the fake when off.

No database is touched: constructors that would open a connection are given a mock.
"""

from unittest.mock import MagicMock

import pytest

from app.core.switches import use_real
from app.services import fakes, registry

SWITCHES = (
    "USE_REAL_LISTINGS",
    "USE_REAL_FINANCE",
    "USE_REAL_RAG",
    "USE_REAL_CONVERSATIONS",
    "USE_REAL_LEADS",
    "USE_REAL_AGENT",
)


@pytest.fixture(autouse=True)
def _clean_switches(monkeypatch):
    for name in SWITCHES:
        monkeypatch.delenv(name, raising=False)
    registry._real_agent.cache_clear()
    yield
    registry._real_agent.cache_clear()


# ------------------------------------------------------------------ the helper

@pytest.mark.parametrize("value", ["1", "true", "TRUE", "True", "yes", "YES", " yes "])
def test_use_real_on_values(monkeypatch, value):
    monkeypatch.setenv("USE_REAL_AGENT", value)
    assert use_real("USE_REAL_AGENT") is True


@pytest.mark.parametrize("value", ["", "0", "false", "no", "off", "2", "y", "on"])
def test_use_real_off_values(monkeypatch, value):
    monkeypatch.setenv("USE_REAL_AGENT", value)
    assert use_real("USE_REAL_AGENT") is False


def test_use_real_unset_is_off():
    assert use_real("USE_REAL_AGENT") is False


# ------------------------------------------------------------------ switches off

@pytest.mark.parametrize("getter, fake", [
    (registry.get_listing_repo, fakes.FakeListingRepo),
    (registry.get_finance, fakes.FakeFinance),
    (registry.get_rag, fakes.FakeRag),
    (registry.get_conversation_store, fakes.FakeConversationStore),
    (registry.get_lead_store, fakes.FakeLeadStore),
    (registry.get_agent, fakes.FakeAgent),
])
def test_switch_off_returns_fake(getter, fake):
    assert isinstance(getter(), fake)


# ------------------------------------------------------------------ switches on

def test_listings_on(monkeypatch):
    from app.db.listing_repo import RealListingRepo

    monkeypatch.setenv("USE_REAL_LISTINGS", "true")
    monkeypatch.setattr("app.core.db.get_engine", lambda: MagicMock(name="engine"))
    assert isinstance(registry.get_listing_repo(), RealListingRepo)


def test_finance_on(monkeypatch):
    from app.finance.service import RealFinance

    monkeypatch.setenv("USE_REAL_FINANCE", "1")
    assert isinstance(registry.get_finance(), RealFinance)


def test_rag_on(monkeypatch):
    from app.rag import search

    sentinel = MagicMock(name="real_rag")
    monkeypatch.setenv("USE_REAL_RAG", "yes")
    monkeypatch.setattr(search, "get_rag", lambda: sentinel)
    assert registry.get_rag() is sentinel


def test_conversations_on(monkeypatch):
    from app.services.conversation_store import RealConversationStore

    monkeypatch.setenv("USE_REAL_CONVERSATIONS", "True")
    monkeypatch.setattr("app.core.db.SessionLocal", lambda: MagicMock(name="session"))
    assert isinstance(registry.get_conversation_store(), RealConversationStore)


def test_leads_on(monkeypatch):
    from app.db.lead_store import RealLeadStore

    monkeypatch.setenv("USE_REAL_LEADS", "1")
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://u:p@localhost:5432/x")
    store = registry.get_lead_store()
    assert isinstance(store, RealLeadStore)
    # Constructing it does not connect; the URL is only normalised for psycopg.
    assert store.url == "postgresql://u:p@localhost:5432/x"


def test_agent_on_is_one_instance_per_process(monkeypatch):
    from app.agent.graph import RealAgent

    monkeypatch.setenv("USE_REAL_AGENT", "TRUE")
    agent = registry.get_agent()
    assert isinstance(agent, RealAgent)
    # The checkpointer lives on the instance, so every request must get the same one.
    assert registry.get_agent() is agent
