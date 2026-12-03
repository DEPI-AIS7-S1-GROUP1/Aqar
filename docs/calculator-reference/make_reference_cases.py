"""Generate docs/calculator-reference/cases.json (the 25 reference cases of S2-M5-01).

INDEPENDENT of the app code on purpose: it imports nothing from ``app``, uses only the
standard library, and does its arithmetic with ``decimal.Decimal`` (60 digits) instead of
``float``. The formulas are taken straight from docs/calculator-reference/README.md:

* developer plan: down = price * down% / 100 (month 0); delivery = price * delivery% / 100
  (month ``delivery_month``); installment = (price - down - delivery) / count, unrounded;
  count = years * 12 (monthly) or years * 4 (quarterly, months 3, 6, 9, ...).
* bank loan: PMT = loan * r / (1 - (1 + r) ** -n), r = rate / 100 / 12, n = years * 12.
* NPV (Convention A): sum(amount_t / (1 + annual_discount) ** (t / 12)); month 0 is undiscounted.

Run:  python docs/calculator-reference/make_reference_cases.py
"""

from __future__ import annotations

import json
from decimal import Decimal as D
from decimal import getcontext
from pathlib import Path

getcontext().prec = 60

# (id, group, kind, price, down_pct, years, frequency, delivery_pct, delivery_month,
#  bank_rate_pct, discount_rate_pct)
CASES = [
    # dev_monthly, 0% interest, 5..10 years
    ("01", "dev_monthly", "developer", 3_000_000, 10, 5, "monthly", 0, None, None, 0),
    ("02", "dev_monthly", "developer", 4_500_000, 15, 6, "monthly", 0, None, None, 10),
    ("03", "dev_monthly", "developer", 6_000_000, 20, 7, "monthly", 0, None, None, 15),
    ("04", "dev_monthly", "developer", 8_000_000, 5, 8, "monthly", 0, None, None, 20),
    ("05", "dev_monthly", "developer", 5_250_000, 25, 9, "monthly", 0, None, None, 25),
    ("06", "dev_monthly", "developer", 12_000_000, 30, 10, "monthly", 0, None, None, 27.5),
    # dev_quarterly, 0% interest, 5..10 years
    ("07", "dev_quarterly", "developer", 3_600_000, 10, 5, "quarterly", 0, None, None, 0),
    ("08", "dev_quarterly", "developer", 4_800_000, 12.5, 6, "quarterly", 0, None, None, 10),
    ("09", "dev_quarterly", "developer", 7_000_000, 20, 7, "quarterly", 0, None, None, 15),
    ("10", "dev_quarterly", "developer", 9_500_000, 15, 8, "quarterly", 0, None, None, 20),
    ("11", "dev_quarterly", "developer", 2_750_000, 10, 9, "quarterly", 0, None, None, 25),
    ("12", "dev_quarterly", "developer", 15_000_000, 35, 10, "quarterly", 0, None, None, 27.5),
    # financing: bank loan, rates 8..24 %, terms 5..15 years
    ("13", "financing", "bank", 3_000_000, 20, 5, "monthly", None, None, 8, 0),
    ("14", "financing", "bank", 4_000_000, 25, 7, "monthly", None, None, 12, 10),
    ("15", "financing", "bank", 5_500_000, 30, 10, "monthly", None, None, 16, 15),
    ("16", "financing", "bank", 7_200_000, 40, 12, "monthly", None, None, 20, 20),
    ("17", "financing", "bank", 6_000_000, 50, 15, "monthly", None, None, 24, 27.5),
    # zero_down: a real 0 % down payment
    ("18", "zero_down", "developer", 2_400_000, 0, 8, "monthly", 0, None, None, 15),
    ("19", "zero_down", "developer", 3_000_000, 0, 6, "quarterly", 10, 36, None, 20),
    # full_down: 100 % down, installment 0, NPV = price
    ("20", "full_down", "developer", 3_300_000, 100, 15, "monthly", 0, None, None, 20),
    ("21", "full_down", "developer", 4_200_000, 100, 10, "quarterly", 0, None, None, 25),
    # dev_delivery: delivery payment 10..15 % in month 24, 36 or 48
    ("22", "dev_delivery", "developer", 5_000_000, 10, 8, "monthly", 10, 24, None, 15),
    ("23", "dev_delivery", "developer", 6_500_000, 10, 8, "monthly", 15, 36, None, 20),
    ("24", "dev_delivery", "developer", 4_000_000, 15, 7, "monthly", 12.5, 48, None, 10),
    ("25", "dev_delivery", "developer", 9_000_000, 10, 10, "quarterly", 15, 48, None, 27.5),
]


def npv(flows: list[tuple[int, D]], discount_pct: D) -> D:
    base = 1 + discount_pct / 100
    return sum((amt / (base ** (D(t) / 12)) for t, amt in flows), D(0))


def build(case) -> dict:
    cid, group, kind, price, down_pct, years, freq, dlv_pct, dlv_month, rate, disc = case
    price, down_pct, disc = D(str(price)), D(str(down_pct)), D(str(disc))
    down = price * down_pct / 100
    flows: list[tuple[int, D]] = [(0, down)]
    out: dict = {"id": cid, "group": group, "kind": kind}

    if kind == "developer":
        dlv_pct = D(str(dlv_pct))
        delivery = price * dlv_pct / 100
        remaining = price - down - delivery
        count = years * (12 if freq == "monthly" else 4)
        step = 1 if freq == "monthly" else 3
        installment = remaining / count if remaining > 0 else D(0)
        n_rows = count if remaining > 0 else 0
        flows += [(i * step, installment) for i in range(1, n_rows + 1)]
        if delivery > 0:
            flows.append((dlv_month, delivery))
        monthly_eq = installment / (3 if freq == "quarterly" else 1)
        out["inputs"] = {
            "price_egp": float(price), "down_payment_pct": float(down_pct), "years": years,
            "frequency": freq, "delivery_payment_pct": float(dlv_pct),
            "delivery_month": dlv_month, "annual_discount_rate_pct": float(disc),
        }
        out["expected"] = {
            "down_payment_egp": float(down), "delivery_payment_egp": float(delivery),
            "installment_count": n_rows, "installment_egp": float(installment),
            "monthly_equivalent_egp": float(monthly_eq), "total_paid_egp": float(price),
        }
    else:
        loan = price - down
        n = years * 12
        r = D(str(rate)) / 100 / 12
        pmt = loan * r / (1 - (1 + r) ** (-n))
        flows += [(m, pmt) for m in range(1, n + 1)]
        out["inputs"] = {
            "price_egp": float(price), "down_payment_pct": float(down_pct), "years": years,
            "annual_interest_rate_pct": float(D(str(rate))),
            "annual_discount_rate_pct": float(disc),
        }
        out["expected"] = {
            "down_payment_egp": float(down), "installment_count": n,
            "installment_egp": float(pmt), "monthly_equivalent_egp": float(pmt),
            "total_paid_egp": float(down + pmt * n),
        }
    out["expected"]["npv_egp"] = float(npv(flows, disc))
    return out


def main() -> None:
    cases = [build(c) for c in CASES]
    assert len(cases) == 25
    path = Path(__file__).with_name("cases.json")
    path.write_text(json.dumps(cases, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"wrote {len(cases)} cases to {path}")


if __name__ == "__main__":
    main()
