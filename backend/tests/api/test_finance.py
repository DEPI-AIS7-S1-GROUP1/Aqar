"""S2-M5-03 tests: GET /listings/{id}/plans and POST /compare.

The router is tested through the registry (dependency overrides). The listing repo is a
stub that serves the Sprint 2 mock listings; the finance stub calls the real calculator
(``app.finance.schedule.build_plan``), so the numbers checked here come from code that
this test file did not write.
"""

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.contracts import Listing, PaymentPlan, PlanResult
from app.finance.schedule import build_plan, plan_from_listing
from app.main import app
from app.services.registry import get_finance, get_listing_repo

MOCKS = Path(__file__).resolve().parents[3] / "frontend" / "mocks"
LISTINGS = [
    Listing(**item)
    for item in json.loads((MOCKS / "listings_page.json").read_text(encoding="utf-8"))["items"]
]
A, B, C = LISTINGS[0], LISTINGS[1], LISTINGS[2]


class StubRepo:
    def __init__(self, listings, plans=None):
        self.listings = {x.listing_id: x for x in listings}
        # default: the headline plan published on each listing
        self.plans = plans if plans is not None else {
            x.listing_id: [plan_from_listing(x, as_of=None)] for x in listings
        }

    def get(self, listing_id):
        return self.listings.get(listing_id)

    def plans_for(self, listing_id):
        return self.plans.get(listing_id, [])


class StubFinance:
    def build_plan(self, listing, plan, annual_discount_rate_pct=None):
        return build_plan(listing, plan, annual_discount_rate_pct=annual_discount_rate_pct)


@pytest.fixture
def client():
    yield TestClient(app, raise_server_exceptions=False)
    app.dependency_overrides.clear()


def use(repo):
    app.dependency_overrides[get_listing_repo] = lambda: repo
    app.dependency_overrides[get_finance] = lambda: StubFinance()


def plan_with_delivery_month(listing: Listing, month: int) -> PaymentPlan:
    return plan_from_listing(listing).model_copy(update={"delivery_month": month})


class TestPlans:
    def test_returns_plan_results_without_npv_when_no_rate(self, client):
        use(StubRepo([A], {A.listing_id: [plan_with_delivery_month(A, 36)]}))
        r = client.get(f"/api/v1/listings/{A.listing_id}/plans")
        assert r.status_code == 200
        plans = [PlanResult.model_validate(p) for p in r.json()]
        assert len(plans) == 1
        assert plans[0].listing_id == A.listing_id
        # no default rate in code: NPV is unknown, not 0
        assert plans[0].npv_egp is None
        assert plans[0].annual_discount_rate_pct is None
        assert plans[0].payments is not None

    def test_rate_gives_npv_below_nominal_total(self, client):
        use(StubRepo([A], {A.listing_id: [plan_with_delivery_month(A, 36)]}))
        r = client.get(
            f"/api/v1/listings/{A.listing_id}/plans", params={"annual_discount_rate_pct": 20}
        )
        plan = PlanResult.model_validate(r.json()[0])
        assert plan.annual_discount_rate_pct == 20
        assert plan.npv_egp is not None and 0 < plan.npv_egp < plan.total_paid_egp

    def test_rate_zero_is_a_real_rate(self, client):
        use(StubRepo([A], {A.listing_id: [plan_with_delivery_month(A, 36)]}))
        r = client.get(
            f"/api/v1/listings/{A.listing_id}/plans", params={"annual_discount_rate_pct": 0}
        )
        plan = PlanResult.model_validate(r.json()[0])
        assert plan.annual_discount_rate_pct == 0
        assert plan.npv_egp == pytest.approx(plan.total_paid_egp)

    def test_unknown_listing_is_404_with_error_envelope(self, client):
        use(StubRepo([A]))
        r = client.get("/api/v1/listings/NOPE/plans")
        assert r.status_code == 404
        err = r.json()["error"]
        assert err["code"] == "not_found"
        assert err["request_id"]

    @pytest.mark.parametrize("rate", ["-1", "abc", "inf", "nan"])
    def test_bad_rate_is_422(self, client, rate):
        use(StubRepo([A]))
        r = client.get(
            f"/api/v1/listings/{A.listing_id}/plans", params={"annual_discount_rate_pct": rate}
        )
        assert r.status_code == 422
        assert r.json()["error"]["code"] == "validation_error"

    def test_listing_without_plans_is_an_empty_list(self, client):
        use(StubRepo([A], {}))
        r = client.get(f"/api/v1/listings/{A.listing_id}/plans")
        assert r.status_code == 200 and r.json() == []

    def test_plan_that_cannot_be_built_is_left_out(self, client):
        no_down = PaymentPlan(plan_id="P-bad", years=5, frequency="monthly")
        good = plan_with_delivery_month(A, 36)
        use(StubRepo([A], {A.listing_id: [no_down, good]}))
        r = client.get(f"/api/v1/listings/{A.listing_id}/plans")
        assert r.status_code == 200
        assert [p["plan_id"] for p in r.json()] == [good.plan_id]


class TestCompare:
    def body(self, ids, rate=18.0):
        return {"listing_ids": ids, "annual_discount_rate_pct": rate}

    def test_compare_two_units_uses_first_plan_and_same_rate(self, client):
        second_plan = plan_with_delivery_month(A, 12).model_copy(update={"plan_id": "P-2"})
        use(StubRepo([A, B], {
            A.listing_id: [plan_with_delivery_month(A, 36), second_plan],
            B.listing_id: [plan_with_delivery_month(B, 48)],
        }))
        r = client.post("/api/v1/compare", json=self.body([A.listing_id, B.listing_id]))
        assert r.status_code == 200
        items = r.json()["items"]
        assert [i["listing"]["listing_id"] for i in items] == [A.listing_id, B.listing_id]
        assert items[0]["plan"]["plan_id"] == plan_with_delivery_month(A, 36).plan_id
        for item in items:
            assert item["plan"]["annual_discount_rate_pct"] == 18.0
            assert item["plan"]["npv_egp"] is not None
            assert item["affordability"] is None

    def test_unknown_delivery_gives_warnings_not_zero(self, client):
        unknown = A.model_copy(update={"delivery_payment_pct": None})
        use(StubRepo([unknown, B], {
            A.listing_id: [plan_from_listing(unknown)],
            B.listing_id: [plan_with_delivery_month(B, 48)],
        }))
        r = client.post("/api/v1/compare", json=self.body([A.listing_id, B.listing_id]))
        assert r.status_code == 200
        plan = r.json()["items"][0]["plan"]
        assert plan["delivery_payment_egp"] is None
        assert plan["installment_egp"] is None
        assert plan["payments"] is None
        assert plan["npv_egp"] is None
        assert "delivery_payment_unknown" in plan["warnings"]
        assert "delivery_payment_egp" in plan["missing_fields"]

    def test_missing_listing_is_404(self, client):
        use(StubRepo([A, B]))
        r = client.post("/api/v1/compare", json=self.body([A.listing_id, "NOPE"]))
        assert r.status_code == 404
        assert r.json()["error"]["code"] == "not_found"

    def test_listing_without_plans_still_gets_a_card(self, client):
        use(StubRepo([A, B], {B.listing_id: [plan_with_delivery_month(B, 48)]}))
        r = client.post("/api/v1/compare", json=self.body([A.listing_id, B.listing_id]))
        assert r.status_code == 200
        assert r.json()["items"][0]["plan"] is None
        assert r.json()["items"][1]["plan"] is not None

    def test_three_units_ok(self, client):
        use(StubRepo([A, B, C]))
        r = client.post(
            "/api/v1/compare", json=self.body([A.listing_id, B.listing_id, C.listing_id])
        )
        assert r.status_code == 200 and len(r.json()["items"]) == 3

    @pytest.mark.parametrize("ids", [["A"], ["A", "B", "C", "D"], []])
    def test_wrong_number_of_units_is_422(self, client, ids):
        use(StubRepo([A]))
        r = client.post("/api/v1/compare", json=self.body(ids))
        assert r.status_code == 422

    def test_same_unit_twice_is_422(self, client):
        use(StubRepo([A]))
        r = client.post("/api/v1/compare", json=self.body([A.listing_id, A.listing_id]))
        assert r.status_code == 422

    @pytest.mark.parametrize("payload", [
        {"listing_ids": ["A", "B"]},                                   # no rate: no default
        {"listing_ids": ["A", "B"], "annual_discount_rate_pct": -5},
        {"listing_ids": ["A", "B"], "annual_discount_rate_pct": None},
    ])
    def test_rate_is_required_and_not_negative(self, client, payload):
        use(StubRepo([A, B]))
        r = client.post("/api/v1/compare", json=payload)
        assert r.status_code == 422
        assert r.json()["error"]["code"] == "validation_error"

    def test_infinite_rate_is_422(self, client):
        use(StubRepo([A, B]))
        r = client.post(
            "/api/v1/compare",
            content=f'{{"listing_ids": ["{A.listing_id}", "{B.listing_id}"], "annual_discount_rate_pct": Infinity}}',
            headers={"content-type": "application/json"},
        )
        assert r.status_code == 422
