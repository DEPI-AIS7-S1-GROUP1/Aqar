"""S2-M5-03 tests: POST /events/listing-view and the listing-view store."""

from unittest.mock import MagicMock, patch

import pytest
from app.core.auth import get_current_user
from app.db.listing_views import (
    InMemoryListingViewStore,
    PostgresListingViewStore,
    get_listing_view_store,
)
from app.main import app
from app.services.registry import get_listing_repo
from fastapi.testclient import TestClient

from tests.api.test_finance import A, StubRepo

USER = {"user_id": "u-123", "email": "someone@example.com", "role": "customer"}


@pytest.fixture
def client():
    yield TestClient(app, raise_server_exceptions=False)
    app.dependency_overrides.clear()


@pytest.fixture
def store():
    s = InMemoryListingViewStore()
    app.dependency_overrides[get_listing_view_store] = lambda: s
    app.dependency_overrides[get_listing_repo] = lambda: StubRepo([A])
    app.dependency_overrides[get_current_user] = lambda: USER
    return s


def test_view_is_stored_with_listing_and_opaque_user_id_only(client, store):
    r = client.post("/api/v1/events/listing-view", json={"listing_id": A.listing_id})
    assert r.status_code == 204 and r.content == b""
    assert len(store.views) == 1
    view = store.views[0]
    assert (view.listing_id, view.user_id) == (A.listing_id, "u-123")
    assert set(vars(view)) == {"listing_id", "user_id", "at"}  # no email, no IP, no body


def test_unknown_listing_is_404_and_nothing_stored(client, store):
    r = client.post("/api/v1/events/listing-view", json={"listing_id": "NOPE"})
    assert r.status_code == 404
    assert r.json()["error"]["code"] == "not_found"
    assert store.views == []


@pytest.mark.parametrize("payload", [{}, {"listing_id": ""}, {"listing_id": 5}])
def test_bad_body_is_422(client, store, payload):
    assert client.post("/api/v1/events/listing-view", json=payload).status_code == 422
    assert store.views == []


def test_needs_a_signed_in_user(client):
    app.dependency_overrides[get_listing_repo] = lambda: StubRepo([A])
    r = client.post("/api/v1/events/listing-view", json={"listing_id": A.listing_id})
    assert r.status_code in (401, 403)


def test_registry_gives_fake_unless_real_leads_switch_is_on(monkeypatch):
    monkeypatch.delenv("USE_REAL_LEADS", raising=False)
    assert isinstance(get_listing_view_store(), InMemoryListingViewStore)
    monkeypatch.setenv("USE_REAL_LEADS", "1")
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://u:p@h/db")
    store = get_listing_view_store()
    assert isinstance(store, PostgresListingViewStore)
    assert store.url == "postgresql://u:p@h/db"


def test_postgres_store_inserts_one_row_with_bound_parameters():
    # Not a database test: it only checks the SQL and that values are bound, not formatted.
    conn = MagicMock()
    with patch("psycopg.connect") as connect:
        connect.return_value.__enter__.return_value = conn
        PostgresListingViewStore("postgresql://x/y").record("NC-001", "u-1")
    sql, params = conn.execute.call_args[0]
    assert "INSERT INTO listing_views" in sql and "NC-001" not in sql
    assert params == ("NC-001", "u-1")


def test_postgres_store_needs_database_url(monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    with pytest.raises(RuntimeError):
        PostgresListingViewStore()
