"""S2-M5-01: the 25 reference cases in docs/calculator-reference/cases.json.

The expected values were produced by docs/calculator-reference/make_reference_cases.py, which
uses no app code and Decimal arithmetic. Developer cases run through RealFinance.build_plan,
bank cases through mortgage_schedule + plan_npv. A few cases are also checked by hand below.
"""

import json
import sys
from datetime import UTC, datetime
from pathlib import Path

import pytest

BACKEND = Path(__file__).parent.parent.parent
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from app.contracts import Listing, PaymentPlan
from app.finance.calculator import plan_npv
from app.finance.schedule import mortgage_schedule
from app.finance.service import RealFinance

CASES = json.loads(
    (BACKEND.parent / "docs" / "calculator-reference" / "cases.json").read_text(encoding="utf-8")
)
EGP = 0.01


def _listing(price: float, years: int, frequency: str) -> Listing:
    return Listing(
        listing_id="REF", source_url="https://example.com/ref", collected_at=datetime(2026, 11, 1, tzinfo=UTC),
        collected_by="ref", area="new_cairo", developer="ref", price_egp=price, area_sqm=100.0,
        down_payment_pct=10.0, years=years, frequency=frequency,
    )


def _run(case):
    i = case["inputs"]
    if case["kind"] == "developer":
        plan = PaymentPlan(
            plan_id=f"REF-{case['id']}", down_payment_pct=i["down_payment_pct"],
            down_payment_source="pct", years=i["years"], frequency=i["frequency"],
            delivery_payment_pct=i["delivery_payment_pct"], delivery_month=i["delivery_month"],
        )
        listing = _listing(i["price_egp"], i["years"], i["frequency"])
        return RealFinance().build_plan(listing, plan, i["annual_discount_rate_pct"])
    result = mortgage_schedule(
        listing_id="REF", plan_id=f"REF-{case['id']}", price_egp=i["price_egp"],
        down_payment_egp=i["price_egp"] * i["down_payment_pct"] / 100,
        annual_interest_rate_pct=i["annual_interest_rate_pct"], years=i["years"],
    )
    return plan_npv(result, i["annual_discount_rate_pct"])


def test_there_are_25_cases_in_the_documented_groups():
    assert len(CASES) == 25
    groups = [c["group"] for c in CASES]
    assert {g: groups.count(g) for g in set(groups)} == {
        "dev_monthly": 6, "dev_quarterly": 6, "financing": 5, "zero_down": 2,
        "full_down": 2, "dev_delivery": 4,
    }


@pytest.mark.parametrize("case", CASES, ids=[f"case{c['id']}-{c['group']}" for c in CASES])
def test_reference_case(case):
    r, e = _run(case), case["expected"]
    assert r.down_payment_egp == pytest.approx(e["down_payment_egp"], abs=EGP)
    assert r.installment_count == e["installment_count"]
    assert r.installment_egp == pytest.approx(e["installment_egp"], abs=EGP)
    assert r.monthly_equivalent_egp == pytest.approx(e["monthly_equivalent_egp"], abs=EGP)
    assert r.total_paid_egp == pytest.approx(e["total_paid_egp"], abs=EGP)
    assert r.npv_egp == pytest.approx(e["npv_egp"], abs=EGP)
    assert r.annual_discount_rate_pct == case["inputs"]["annual_discount_rate_pct"]
    if "delivery_payment_egp" in e:
        assert r.delivery_payment_egp == pytest.approx(e["delivery_payment_egp"], abs=EGP)
    assert r.warnings == [] and r.missing_fields == []


# ---- by hand, no generator ----

def test_case01_by_hand():
    # 3,000,000 x 10% = 300,000 down; 2,700,000 / 60 months = 45,000; rate 0 -> NPV = price
    r = _run(CASES[0])
    assert (r.down_payment_egp, r.installment_egp, r.npv_egp) == (300_000, 45_000, pytest.approx(3_000_000))


def test_case23_by_hand():
    # 6,500,000: down 650,000, delivery 15% = 975,000 in month 36; (6,500,000-650,000-975,000)/96 = 50,781.25
    r = _run(CASES[22])
    assert r.installment_egp == 50_781.25 and r.delivery_payment_egp == 975_000
    assert sum(p.amount_egp for p in r.payments if p.month == 36) == pytest.approx(50_781.25 + 975_000)


def test_case13_pmt_matches_textbook_value():
    # loan 2,400,000, 8% a year, 60 months: PMT = 2,400,000 * r / (1 - (1+r)^-60), r = 0.08/12 -> 48,663.35
    assert _run(CASES[12]).installment_egp == pytest.approx(48_663.35, abs=EGP)


def test_pmt_known_sheet_example():
    # Google Sheets =PMT(0.12/12, 12, -100000) = 8884.8788 (widely published example)
    r = mortgage_schedule(listing_id="X", plan_id="X", price_egp=100_000, down_payment_egp=0,
                          annual_interest_rate_pct=12, years=1)
    assert r.installment_egp == pytest.approx(8884.88, abs=EGP)


def test_zero_interest_bank_loan_splits_evenly():
    r = mortgage_schedule(listing_id="X", plan_id="X", price_egp=1_200_000, down_payment_egp=0,
                          annual_interest_rate_pct=0, years=5)
    assert r.installment_egp == pytest.approx(20_000)
