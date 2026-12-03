"""S2-M5-01 / S2-M5-02: RealFinance, the real implementation of the ``Finance`` protocol.

The protocol lives in ``app/services/interfaces.py`` (Member 2's branch, Appendix C). This
class matches it structurally, so it does not import it: nothing here depends on that branch.

Pure code: no LLM call, no network. Every number comes from ``schedule.py``,
``calculator.py`` (NPV) and ``affordability.py``.
"""

from __future__ import annotations

from app.contracts import AffordabilityResult, Listing, PaymentPlan, PlanResult, Slots
from app.finance.affordability import check_affordability_for_slots
from app.finance.schedule import build_plan as _build_plan


class RealFinance:
    def build_plan(
        self,
        listing: Listing,
        plan: PaymentPlan,
        annual_discount_rate_pct: float | None = None,
    ) -> PlanResult:
        """developer_schedule + NPV when a discount rate is given.

        Raises ``PlanNotComputable`` (a ``ValueError``) when the down payment is not
        published: ``PlanResult`` cannot hold an unknown down payment, so no result is
        built and ``missing_fields`` on the exception says what to show as "not published".
        An unknown delivery payment or month does NOT raise: the result has
        ``payments=None``, ``npv_egp=None`` and warnings.
        """
        return _build_plan(listing, plan, annual_discount_rate_pct=annual_discount_rate_pct)

    def affordability(self, slots: Slots, plan: PlanResult) -> AffordabilityResult:
        """Uses only confirmed slots. The 15% threshold comes from affordability_config.json."""
        return check_affordability_for_slots(plan, slots)
