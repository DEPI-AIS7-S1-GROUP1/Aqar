"""Property search, plan affordability evaluation, and deterministic ranking."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from app.agent.deps import get_deps
from app.contracts import AffordabilityEntry, LeadState, Listing, SearchQuery, Slots

_STATUS_RANK = {"fit": 0, "tight": 1, "unknown": 2, "not_fit": 3}
_NOT_FIT_REPLY = "الوحدة اللي طلبتها مش مناسبة لإمكانياتك المالية الحالية."
# No unit found: a fixed reply (no LLM call), with the area chips to try another area.
_NO_RESULTS_REPLY = (
    "مش لاقي دلوقتي وحدات متاحة في حدود اللي قلته. تحب نشوف منطقة تانية، "
    "ولا أوصلك بمستشار من الفريق؟"
)
CASH_PLAN_ID = "cash"
CASH_FLAG = "cash_budget"
# Area names for the card intro. No digits on purpose ("6 أكتوبر" -> "أكتوبر"): the
# intro is built here, without numbers, so the LLM never restates prices or IDs and
# the number guard has nothing to reject. The cards carry every number.
AREA_LABELS_AR = {
    "new_cairo": "التجمع",
    "sheikh_zayed": "الشيخ زايد",
    "october_6": "أكتوبر",
    "new_capital": "العاصمة الإدارية",
    "mostakbal_city": "مستقبل سيتي",
    "north_coast_ras_el_hekma": "الساحل الشمالي",
    "maadi": "المعادي",
}


def card_intro(slots: Slots, matched_area: bool) -> str:
    """The sentence sent with the cards. Built in code; never contains a number."""
    areas = _confirmed(slots.areas)
    area = areas[0] if isinstance(areas, list) and areas else None
    label = AREA_LABELS_AR.get(area) if matched_area and area else None
    if label:
        return f"دي وحدات في {label} ممكن تناسبك، التفاصيل في الكروت."
    return "دي وحدات ممكن تناسبك، التفاصيل في الكروت."


def _confirmed(slot: Any) -> Any | None:
    if slot is None or not getattr(slot, "confirmed", False):
        return None
    return getattr(slot, "value", None)


def build_search_query(slots: Slots) -> SearchQuery:
    """Build a query from confirmed slots supported by SearchQuery."""
    areas = _confirmed(slots.areas)
    budget = _confirmed(slots.budget_total_egp)
    return SearchQuery(
        area=areas[0] if isinstance(areas, list) and areas else None,
        max_price_egp=budget,
    )


def _items(page: Any) -> list[Listing]:
    if page is None:
        return []
    if isinstance(page, (list, tuple)):
        return list(page)
    return list(getattr(page, "items", []) or [])


def _requested_listing_id(state: Mapping[str, Any]) -> str | None:
    for key in ("requested_listing_id", "specific_listing_id", "specific_property_id"):
        value = state.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


def _verified_listings(repo: Any, listings: list[Listing]) -> list[Listing]:
    result: list[Listing] = []
    seen: set[str] = set()
    for listing in listings:
        listing_id = listing.listing_id
        if not listing_id or listing_id in seen:
            continue
        # Search results are verified against the canonical repository getter before
        # exposing their IDs to the UI.
        if repo.get(listing_id) is None:
            continue
        seen.add(listing_id)
        result.append(listing)
    return result


def _plan_results(listing: Listing, slots: Slots, repo: Any, finance: Any):
    """Yield only Finance-produced affordability results for available plans."""
    for payment_plan in repo.plans_for(listing.listing_id):
        try:
            built_plan = finance.build_plan(listing, payment_plan)
            result = finance.affordability(slots, built_plan)
        except (NotImplementedError, ValueError):
            # Fakes may omit these services, and PlanNotComputable (a ValueError) means
            # the plan's inputs are not published: the listing stays "unknown".
            continue
        if getattr(result, "listing_id", None) != listing.listing_id:
            continue
        if not callable(getattr(result, "to_entry", None)):
            continue
        yield result


def match_node(
    state: Mapping[str, Any], *, deps: Any | None = None
) -> dict[str, Any]:
    """Search and rank up to three verified properties for this lead."""
    result_state = dict(state)
    lead_state = state.get("lead_state")
    if not isinstance(lead_state, LeadState):
        return result_state

    services = deps if deps is not None else get_deps()
    repo, finance = services.repo, services.finance
    query = build_search_query(lead_state.slots)
    candidates = _items(repo.search(query))
    matched_area = bool(candidates)
    if not candidates:
        # Relax only the location filter. Keep any confirmed total budget intact;
        # down-payment/monthly constraints remain in slots for Finance evaluation.
        candidates = _items(repo.search(query.model_copy(update={"area": None})))

    requested_id = _requested_listing_id(state)
    requested_listing = repo.get(requested_id) if requested_id else None
    if requested_listing is not None and all(
        item.listing_id != requested_id for item in candidates
    ):
        candidates.insert(0, requested_listing)

    listings = _verified_listings(repo, candidates)
    entries_by_key: dict[tuple[str, str], AffordabilityEntry] = {}
    status_by_listing: dict[str, str] = {}
    requested_not_fit = False
    cash = _cash_budget(lead_state.slots)

    for listing in listings:
        statuses: list[str] = []
        if cash is not None:
            # Cash buyer: the whole price is paid at once, so a unit fits when its
            # price is within the confirmed total budget. No plan, no installment.
            status = "fit" if listing.price_egp <= cash else "not_fit"
            entry = AffordabilityEntry(listing_id=listing.listing_id or "",
                                       plan_id=CASH_PLAN_ID, status=status, flags=[CASH_FLAG])
            entries_by_key[(entry.listing_id, entry.plan_id)] = entry
            status_by_listing[listing.listing_id] = status
            if listing.listing_id == requested_id and status == "not_fit":
                requested_not_fit = True
            continue
        for affordability in _plan_results(listing, lead_state.slots, repo, finance):
            entry = affordability.to_entry()
            entries_by_key[(entry.listing_id, entry.plan_id)] = entry
            statuses.append(entry.status)
        # Missing plans or unavailable Finance results stay unknown and are never
        # represented as a fabricated AffordabilityEntry.
        best_status = min(statuses, key=lambda status: _STATUS_RANK[status]) if statuses else "unknown"
        status_by_listing[listing.listing_id] = best_status
        if listing.listing_id == requested_id and best_status == "not_fit":
            requested_not_fit = True

    # Specific requests that Finance marks not_fit are excluded from the cards.
    eligible = [
        item for item in listings
        if not (item.listing_id == requested_id and status_by_listing.get(item.listing_id) == "not_fit")
    ]
    ranked = sorted(
        eligible,
        key=lambda item: (
            _STATUS_RANK[status_by_listing.get(item.listing_id, "unknown")],
            item.price_egp,
            item.listing_id or "",
        ),
    )
    card_ids = [item.listing_id for item in ranked[:3] if item.listing_id]

    # Replace entries for evaluated listings, preserving other previously shown
    # affordability results while making repeated match runs idempotent.
    evaluated_ids = {item.listing_id for item in listings if item.listing_id}
    preserved = [entry for entry in lead_state.affordability if entry.listing_id not in evaluated_ids]
    updated_affordability = preserved + list(entries_by_key.values())
    shown = list(dict.fromkeys([*lead_state.shown_listing_ids, *card_ids]))
    updated_lead_state = lead_state.model_copy(update={
        "affordability": updated_affordability,
        "shown_listing_ids": shown,
    })
    result_state["lead_state"] = updated_lead_state
    result_state["card_listing_ids"] = card_ids
    result_state["affordability"] = updated_affordability
    from app.agent import phrases
    from app.agent.nodes.ask import low_value_note
    from app.agent.nodes.guard import numbers_in

    if requested_not_fit:
        reply = _NOT_FIT_REPLY
    elif card_ids:
        reply = card_intro(lead_state.slots, matched_area)
    else:
        reply = _NO_RESULTS_REPLY
        result_state["quick_replies"] = list(phrases.QUICK_REPLIES["area"])
    note = low_value_note({**state, "lead_state": updated_lead_state}, services)
    reply = f"{note}\n\n{reply}" if note else reply
    result_state["reply_text"] = reply
    # Built in code from the customer's amount and the listings: the guard accepts it.
    result_state["authorized_numbers"] = [*(state.get("authorized_numbers") or []),
                                          *numbers_in(reply)]
    return result_state


def _cash_budget(slots: Slots) -> float | None:
    """The confirmed total budget when the customer is on the cash path, else None."""
    budget = _confirmed(slots.budget_total_egp)
    installments = (_confirmed(slots.down_payment_available_egp) is not None
                    and _confirmed(slots.monthly_capacity_egp) is not None)
    return float(budget) if budget is not None and not installments else None


match_properties = match_node
