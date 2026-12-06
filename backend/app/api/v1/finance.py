"""Finance endpoints (S2-M5-03): payment plans of one unit, and the compare card.

GET  /api/v1/listings/{listing_id}/plans?annual_discount_rate_pct=
POST /api/v1/compare

Rules:
* Listings and plans come from ``get_listing_repo()``, numbers from ``get_finance()``.
  This file imports no other member's module.
* Every number is built by code. A router never computes money.
* There is no default discount rate. Without one, ``npv_egp`` and
  ``annual_discount_rate_pct`` stay ``None`` (unknown, never 0). The frontend sends the
  rate and shows it on screen.
* A plan that cannot be built (for example an unpublished down payment) is left out of
  /plans, and its ``UnitCard.plan`` is ``None`` in /compare. It is never turned into 0.
* ``UnitCard.affordability`` stays ``None`` here: it needs the customer's slots, which
  belong to the conversation, not to this endpoint.
* Nothing personal is logged: only listing and plan ids.
"""

from __future__ import annotations

import logging
import math
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Path, Query, status

from app.contracts import (
    CompareRequest,
    CompareResult,
    Listing,
    PaymentPlan,
    PlanResult,
    UnitCard,
)
from app.core.auth import public_listing
from app.services.interfaces import Finance, ListingRepo
from app.services.registry import get_finance, get_listing_repo

logger = logging.getLogger(__name__)

router = APIRouter()


def _check_rate(rate: float | None) -> None:
    """422 for NaN/inf. The ge=0 check is done by the request models."""
    if rate is not None and not math.isfinite(rate):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="annual_discount_rate_pct must be a finite number",
        )


def _listing_or_404(repo: ListingRepo, listing_id: str) -> Listing:
    listing = repo.get(listing_id)
    if listing is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Listing {listing_id} not found",
        )
    return listing


def _build(
    finance: Finance, listing: Listing, plan: PaymentPlan, rate: float | None
) -> PlanResult | None:
    """One PlanResult, or None when the published numbers are not enough to build it."""
    try:
        return finance.build_plan(listing, plan, rate)
    except ValueError as exc:  # PlanNotComputable and contradicting inputs both land here
        logger.warning(
            "plan not computable",
            extra={"listing_id": listing.listing_id, "plan_id": plan.plan_id,
                   "reason": type(exc).__name__},
        )
        return None


@router.get(
    "/listings/{listing_id}/plans",
    response_model=list[PlanResult],
    summary="Payment plans of one unit",
    description=(
        "Builds every payment plan of the listing. Pass annual_discount_rate_pct to get "
        "npv_egp; without it npv_egp is null."
    ),
    tags=["finance"],
)
def listing_plans(
    listing_id: Annotated[str, Path(min_length=1)],
    repo: Annotated[ListingRepo, Depends(get_listing_repo)],
    finance: Annotated[Finance, Depends(get_finance)],
    annual_discount_rate_pct: Annotated[
        float | None, Query(ge=0, allow_inf_nan=False)
    ] = None,
) -> list[PlanResult]:
    listing = _listing_or_404(repo, listing_id)
    results = (
        _build(finance, listing, plan, annual_discount_rate_pct)
        for plan in repo.plans_for(listing_id)
    )
    return [r for r in results if r is not None]


@router.post(
    "/compare",
    response_model=CompareResult,
    summary="Compare 2-3 units",
    description="First plan of each unit, all with the same discount rate.",
    tags=["finance"],
)
def compare(
    body: CompareRequest,
    repo: Annotated[ListingRepo, Depends(get_listing_repo)],
    finance: Annotated[Finance, Depends(get_finance)],
) -> CompareResult:
    _check_rate(body.annual_discount_rate_pct)
    if len(set(body.listing_ids)) != len(body.listing_ids):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="listing_ids must be different units",
        )

    cards: list[UnitCard] = []
    for listing_id in body.listing_ids:
        listing = _listing_or_404(repo, listing_id)
        plans = repo.plans_for(listing_id)
        plan = (
            _build(finance, listing, plans[0], body.annual_discount_rate_pct)
            if plans else None
        )
        cards.append(UnitCard(listing=public_listing(listing), plan=plan))
    return CompareResult(items=cards)
