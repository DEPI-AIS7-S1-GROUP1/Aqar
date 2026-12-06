"""Listing.notes are internal (round 3, bug 7): brokers only, never on customer views."""

from datetime import UTC, datetime

import pytest
from fastapi.security import HTTPAuthorizationCredentials
from fastapi.testclient import TestClient

from app.contracts import Listing, ListingPage
from app.core import auth
from app.core.auth import is_broker_request
from app.main import app
from app.services.registry import get_listing_repo

NOTES = "Ad says 10% down, project info says 5%. | Photos: https://example.test/p"


class Repo:
    listing = Listing(listing_id="SZ-005", source_url="https://example.test/u",
                      collected_at=datetime.now(UTC), collected_by="fixture",
                      area="sheikh_zayed", developer="dev", price_egp=5_000_000,
                      area_sqm=120, notes=NOTES)

    def get(self, listing_id):
        return self.listing if listing_id == "SZ-005" else None

    def search(self, query, limit=12, offset=0):
        return ListingPage(items=[self.listing], total=1, limit=limit, offset=offset)

    def plans_for(self, listing_id):
        return []


@pytest.fixture
def client_as():
    def build(broker: bool):
        app.dependency_overrides[get_listing_repo] = lambda: Repo()
        app.dependency_overrides[is_broker_request] = lambda: broker
        return TestClient(app)

    yield build
    app.dependency_overrides.clear()


@pytest.mark.parametrize("path", ["/api/v1/listings/SZ-005", "/api/v1/listings"])
def test_customers_never_get_notes(client_as, path):
    body = client_as(False).get(path).json()
    listing = body if "listing_id" in body else body["items"][0]
    assert listing["notes"] is None


def test_brokers_still_see_notes(client_as):
    assert client_as(True).get("/api/v1/listings/SZ-005").json()["notes"] == NOTES


def test_compare_cards_have_no_notes(client_as):
    from app.services.registry import get_finance

    app.dependency_overrides[get_finance] = lambda: None
    client = client_as(True)  # even a broker: compare is a customer view
    repo = Repo()
    other = repo.listing.model_copy(update={"listing_id": "SZ-006"})
    app.dependency_overrides[get_listing_repo] = lambda: type(
        "R", (Repo,), {"get": lambda self, i: {"SZ-005": repo.listing, "SZ-006": other}.get(i)})()
    res = client.post("/api/v1/compare",
                      json={"listing_ids": ["SZ-005", "SZ-006"], "annual_discount_rate_pct": 20})
    assert res.status_code == 200, res.text
    assert all(item["listing"]["notes"] is None for item in res.json()["items"])


def test_is_broker_request_reads_the_token_role(monkeypatch):
    monkeypatch.setattr(auth.settings, "JWT_SECRET", "test-secret-for-notes")

    def creds(role):
        token = auth.create_access_token("usr_1", role)
        return HTTPAuthorizationCredentials(scheme="Bearer", credentials=token)

    assert is_broker_request(creds("broker")) is True
    assert is_broker_request(creds("customer")) is False
    assert is_broker_request(None) is False
    assert is_broker_request(HTTPAuthorizationCredentials(scheme="Bearer", credentials="junk")) is False
