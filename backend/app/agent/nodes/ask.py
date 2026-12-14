"""Missing-slot selection and one question per turn, built from fixed templates.

No LLM: every question comes from ``app.agent.phrases`` (Egyptian Arabic, with a
short hint and an example). Asking the same slot again right after uses the next
wording, so the customer never reads the same words twice in a row.
"""

from __future__ import annotations

import logging
import math
from collections.abc import Mapping
from typing import Any

from app.agent import phrases
from app.agent.nodes.guard import numbers_in
from app.agent.nodes.match import AREA_LABELS_AR
from app.contracts import LeadState, SearchQuery, Slots

logger = logging.getLogger(__name__)

# First wording of each slot (kept for callers and tests that want "the" question).
_FALLBACKS = {slot: options[0] for slot, options in phrases.ASK_TEMPLATES.items()}


def _is_filled(slot: Any, *, require_collection_value: bool = False) -> bool:
    if slot is None or not slot.confirmed or slot.value is None:
        return False
    return not (require_collection_value and not slot.value)


def cash_path(slots: Slots) -> bool:
    """The customer confirmed a total (cash) budget: no down payment or installment needed."""
    return _is_filled(slots.budget_total_egp)


def select_missing_slot(slots_or_state: Slots | LeadState) -> str | None:
    """Choose the next slot to ask about, in a fixed order.

    area -> budget_kind (an amount that may be the whole budget or the down payment)
    -> down_payment -> monthly (skipped on the cash path) -> timeline -> purpose.
    """
    slots = slots_or_state.slots if isinstance(slots_or_state, LeadState) else slots_or_state
    if not _is_filled(slots.areas, require_collection_value=True):
        return "area"
    budget = slots.budget_total_egp
    if budget.value is not None and not budget.confirmed:
        return "budget_kind"
    ordered: list[tuple[str, Any]] = []
    if not cash_path(slots):
        ordered += [("down_payment", slots.down_payment_available_egp),
                    ("monthly", slots.monthly_capacity_egp)]
    ordered += [("timeline", slots.timeline), ("purpose", slots.purpose)]
    for name, slot in ordered:
        if not _is_filled(slot):
            return name
    return None


def _fallback_question(slot: str) -> str:
    return _FALLBACKS[slot]


def question_for(slot: str, attempt: int = 0, slots: Slots | None = None,
                 text: str | None = None) -> str:
    """The template for ``slot`` on its ``attempt``-th ask in a row."""
    if slot == "area" and attempt == 0 and text and phrases.is_broad_area(text):
        return phrases.AREA_TOO_BROAD
    if slot == "budget_kind":
        value = slots.budget_total_egp.value if slots is not None else None
        if value is None:
            return phrases.ask_text("down_payment", attempt)
        return phrases.ask_text("budget_kind", attempt, amount=phrases.arabic_amount(value))
    return phrases.ask_text(slot, attempt)


def generate_question(slot: str) -> str:
    """The first wording for ``slot`` (fixed template, no LLM)."""
    if slot not in phrases.ASK_TEMPLATES:
        raise ValueError(f"unsupported missing slot: {slot}")
    return _fallback_question(slot)


# ---- honest note for an amount below what the listed units need ----

_LOW_NOTES = {
    "down_payment_available_egp": (
        "تمام، سجلت إن المقدم اللي معاك {value}. للأمانة، أقل مقدم متاح عندنا دلوقتي في {area} "
        "حوالي {minimum}، فممكن تزود المقدم شوية أو نشوف منطقة تانية."
    ),
    "monthly_capacity_egp": (
        "تمام، سجلت إن القسط المناسب ليك {value} في الشهر. للأمانة، أقل قسط شهري متاح عندنا "
        "دلوقتي في {area} حوالي {minimum}، فممكن نزود المقدم عشان القسط يقل، أو نشوف منطقة تانية."
    ),
    "budget_total_egp": (
        "تمام، سجلت إن ميزانيتك {value}. للأمانة، أرخص وحدة متاحة عندنا دلوقتي في {area} "
        "سعرها حوالي {minimum}، فممكن نشوف منطقة تانية أو نظام تقسيط."
    ),
}


def _area_minimum(deps: Any, area: str, field: str) -> float | None:
    """The lowest amount any listed unit in ``area`` needs for ``field``, from real data."""
    try:
        page = deps.repo.search(SearchQuery(area=area), limit=100)
    except Exception:  # noqa: BLE001  no data, no note
        return None
    listings = list(getattr(page, "items", page) or [])
    if field == "budget_total_egp":
        prices = [item.price_egp for item in listings if item.price_egp]
        return _round_up(min(prices), 1_000) if prices else None
    values: list[float] = []
    for listing in listings:
        try:
            plans = deps.repo.plans_for(listing.listing_id)
        except Exception:  # no plans: no note
            logger.debug("low-value note: no plans for a listing", exc_info=True)
            continue
        for plan in plans:
            try:
                built = deps.finance.build_plan(listing, plan)
            except Exception:  # fakes, or plan not computable
                logger.debug("low-value note: plan not computable", exc_info=True)
                continue
            amount = (getattr(built, "down_payment_egp", None)
                      if field == "down_payment_available_egp"
                      else getattr(built, "monthly_equivalent_egp", None))
            if isinstance(amount, (int, float)) and amount > 0:
                values.append(float(amount))
    if not values:
        return None
    return _round_up(min(values), 100 if field == "monthly_capacity_egp" else 1_000)


def _round_up(value: float, step: int) -> float:
    """Shown as "حوالي": rounded up, so the customer is never told less than needed."""
    return float(math.ceil(value / step) * step)


def low_value_note(state: Mapping[str, Any], deps: Any | None) -> str:
    """One honest sentence when a money slot set in this turn is below every listed unit.

    Built from the listings in the customer's confirmed area: the lowest down payment,
    monthly installment or price there. No data, no note; never an invented number.
    """
    lead_state = state.get("lead_state")
    if deps is None or not isinstance(lead_state, LeadState):
        return ""
    slots = lead_state.slots
    if not _is_filled(slots.areas, require_collection_value=True):
        return ""
    area = slots.areas.value[0]
    changed = set(state.get("changed_slots") or ())
    for field, template in _LOW_NOTES.items():
        slot = getattr(slots, field)
        if field not in changed or not _is_filled(slot):
            continue
        minimum = _area_minimum(deps, area, field)
        if minimum is not None and slot.value < minimum:
            return template.format(
                value=phrases.arabic_amount(slot.value),
                area=AREA_LABELS_AR.get(area, area),
                minimum=phrases.arabic_amount(minimum),
            )
    return ""


def ask_streak(state: Mapping[str, Any], selected: str | None) -> int:
    """How many times in a row ``selected`` was asked before this turn (0 = new slot)."""
    if selected is None or state.get("asked_slot") != selected:
        return 0
    previous = state.get("ask_streak")
    return (previous if isinstance(previous, int) else 0) + 1


def ask_node(state: Mapping[str, Any], *, deps: Any | None = None) -> dict[str, Any]:
    """LangGraph node that asks exactly one question for the next missing slot."""
    lead_state = state.get("lead_state")
    slots = lead_state.slots if isinstance(lead_state, LeadState) else state.get("slots")
    if not isinstance(slots, Slots):
        slots = Slots()

    selected = select_missing_slot(slots)
    result = dict(state)
    result["ask_slot"] = selected
    if selected is None:
        result["question"] = None
        return result

    streak = ask_streak(state, selected)
    question = question_for(selected, streak, slots, str(state.get("user_text") or ""))
    note = low_value_note(state, deps)
    reply = f"{note}\n\n{question}" if note else question
    result["question"] = question
    result["reply_text"] = reply
    result["ask_streak"] = streak
    result["quick_replies"] = list(phrases.QUICK_REPLIES.get(selected, ()))
    # Every number here was written by code: template examples, the customer's own
    # amount, or a minimum read from the listings. The final guard accepts them.
    result["authorized_numbers"] = [*(state.get("authorized_numbers") or []), *numbers_in(reply)]
    attempts = state.get("asking_attempts", 0)
    result["asking_attempts"] = (attempts if isinstance(attempts, int) else 0) + 1
    logger.info("ask: slot=%s attempt=%d note=%s", selected, streak, bool(note))
    return result
