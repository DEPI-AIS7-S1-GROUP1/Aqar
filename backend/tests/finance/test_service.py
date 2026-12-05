"""S2-M5-01 / 02: RealFinance matches the Finance protocol and keeps unknown as None."""

import inspect
import sys
from datetime import UTC, datetime
from pathlib import Path

import pytest

BACKEND = Path(__file__).parent.parent.parent
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from app.contracts import Listing, PaymentPlan, Slot, Slots
from app.finance.schedule import PlanNotComputable
from app.finance.service import RealFinance


def listing(**kw) -> Listing:
    base = {
        "listing_id": "L1", "source_url": "https://example.com/l1",
        "collected_at": datetime(2026, 11, 1, tzinfo=UTC), "collected_by": "t",
        "area": "new_cairo", "developer": "d", "price_egp": 4_800_000, "area_sqm": 120.0,
        "down_payment_pct": 10.0, "years": 8, "frequency": "quarterly",
    }
    base.update(kw)
    return Listing(**base)


def plan(**kw) -> PaymentPlan:
    base = {
        "plan_id": "P-1", "down_payment_pct": 10.0, "down_payment_source": "pct", "years": 8,
        "frequency": "quarterly", "delivery_payment_pct": 10.0, "delivery_month": 36,
    }
    base.update(kw)
    return PaymentPlan(**base)


def test_signatures_match_finance_protocol():
    # Appendix C: build_plan(listing, plan, annual_discount_rate_pct=None); affordability(slots, plan)
    b = inspect.signature(RealFinance.build_plan).parameters
    assert list(b) == ["self", "listing", "plan", "annual_discount_rate_pct"]
    assert b["annual_discount_rate_pct"].default is None
    assert list(inspect.signature(RealFinance.affordability).parameters) == ["self", "slots", "plan"]


def test_build_plan_without_rate_has_no_npv():
    r = RealFinance().build_plan(listing(), plan())
    assert r.npv_egp is None and r.annual_discount_rate_pct is None
    assert r.payments is not None


def test_build_plan_with_rate_adds_npv_below_total():
    r = RealFinance().build_plan(listing(), plan(), 20.0)
    assert r.annual_discount_rate_pct == 20.0 and 0 < r.npv_egp < r.total_paid_egp


def test_unknown_delivery_is_none_with_warnings_never_zero():
    r = RealFinance().build_plan(listing(), plan(delivery_payment_pct=None, delivery_month=None), 20.0)
    assert r.delivery_payment_egp is None and r.installment_egp is None
    assert r.payments is None and r.npv_egp is None
    assert "delivery_payment_unknown" in r.warnings and "npv_unknown_delivery_payment" in r.warnings


def test_unknown_delivery_month_is_none_with_warnings():
    r = RealFinance().build_plan(listing(), plan(delivery_month=None), 20.0)
    assert r.payments is None and r.npv_egp is None
    assert "delivery_month_unknown" in r.warnings


def test_unknown_down_payment_raises_with_missing_fields():
    with pytest.raises(PlanNotComputable) as e:
        RealFinance().build_plan(listing(), plan(down_payment_pct=None, down_payment_source=None))
    assert "down_payment_pct" in e.value.missing_fields


def test_affordability_uses_confirmed_slots_only():
    p = RealFinance().build_plan(listing(), plan())
    slots = Slots(
        down_payment_available_egp=Slot[float](value=1_000_000, confirmed=True),
        monthly_capacity_egp=Slot[float](value=50_000, confirmed=False),
    )
    r = RealFinance().affordability(slots, p)
    assert r.status == "unknown" and r.missing_fields == ["monthly_capacity_egp"]


def test_affordability_fit_for_confirmed_slots():
    p = RealFinance().build_plan(listing(), plan())
    slots = Slots(
        down_payment_available_egp=Slot[float](value=1_000_000, confirmed=True),
        monthly_capacity_egp=Slot[float](value=50_000, confirmed=True),
    )
    assert RealFinance().affordability(slots, p).status == "fit"


def test_registry_returns_real_finance_only_when_flag_is_on(monkeypatch):
    # S2-M5-01: USE_REAL_FINANCE on (1/true/yes, any case) gives RealFinance;
    # anything else keeps the fake.
    from app.services.fakes import FakeFinance
    from app.services.registry import get_finance

    for value in ("1", "true", "Yes"):
        monkeypatch.setenv("USE_REAL_FINANCE", value)
        assert isinstance(get_finance(), RealFinance)
    for value in ("0", "false", ""):
        monkeypatch.setenv("USE_REAL_FINANCE", value)
        assert isinstance(get_finance(), FakeFinance)
    monkeypatch.delenv("USE_REAL_FINANCE")
    assert isinstance(get_finance(), FakeFinance)
