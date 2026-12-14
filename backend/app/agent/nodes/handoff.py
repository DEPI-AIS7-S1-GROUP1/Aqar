"""State-only lead brief construction and interruptible human handoff."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any

from langgraph.types import interrupt

from app.agent.deps import get_deps
from app.agent.nodes.match import _STATUS_RANK, AREA_LABELS_AR
from app.contracts import (
    Band,
    ConfirmedSlots,
    LeadBrief,
    LeadState,
    MatchedUnit,
    Mode,
    Slots,
)

_OPEN_QUESTIONS = (
    ("areas", "ما المنطقة المناسبة؟"),
    ("down_payment_available_egp", "ما المقدم المتاح؟"),
    ("monthly_capacity_egp", "ما القسط الشهري المناسب؟"),
    ("timeline", "ما توقيت الشراء المتوقع؟"),
    ("purpose", "هل الوحدة للسكن أم للاستثمار؟"),
)
_INSTALLMENT_FIELDS = ("down_payment_available_egp", "monthly_capacity_egp")
# Built in code: full sentences with no time or number the system cannot promise.
# The node does not know the customer's contact details (they never reach the agent),
# so it asks for a contact method; the API swaps in HANDOFF_MESSAGE_WITH_PHONE when the
# customer saved a phone with contact consent.
HANDOFF_MESSAGE_WITH_PHONE = "تمام، هوصلك بمستشار من الفريق في أقرب وقت، وهيتواصل معاك على رقمك."
HANDOFF_MESSAGE_ASK_CONTACT = (
    "تمام، هوصلك بمستشار من الفريق في أقرب وقت. "
    "تحب يتواصل معاك إزاي؟ اكتبلي هنا رقمك أو الطريقة اللي تناسبك، والمستشار هيشوفها."
)
CUSTOMER_HANDOFF_MESSAGE = HANDOFF_MESSAGE_ASK_CONTACT


def _intent_value(state: Mapping[str, Any]) -> str | None:
    patch = state.get("slot_patch")
    intent = state.get("intent") or getattr(patch, "intent", None)
    return getattr(intent, "value", intent)


def _trigger(state: Mapping[str, Any], lead_state: LeadState) -> str:
    intent = _intent_value(state)
    if intent == "human_request":
        return "human_request"
    if intent in {"visit", "visit_or_reserve"} and lead_state.score.band == Band.HOT:
        return "hot_visit_or_reserve"
    flags = state.get("flags", ())
    failures = state.get("failures", {})
    if state.get("sensitive_topic") is True or "sensitive_topic" in flags:
        return "sensitive_topic"
    if state.get("ai_failure") is True or (
        isinstance(failures, Mapping) and failures.get("ai_failure")
    ):
        return "ai_failure"
    attempts = state.get("asking_attempts", state.get("ask_attempts", 0))
    if intent in {"visit", "visit_or_reserve"} and isinstance(attempts, int) and attempts >= 2:
        return "repeat_visit"
    return lead_state.handoff.trigger or "agent_handoff"


def matched_units_for(lead_state: LeadState, shown_ids: Any) -> list[MatchedUnit]:
    """One unit per shown listing id, in the order shown, without duplicates.

    Every card counts, also a unit with no payment plan (affordability "unknown",
    plan_id None). The bug: only units with an affordability entry were listed, so the
    broker saw one unit when the customer was shown three.
    """
    units: list[MatchedUnit] = []
    for listing_id in dict.fromkeys(i for i in shown_ids if i):
        entries = [e for e in lead_state.affordability if e.listing_id == listing_id]
        best = min(entries, key=lambda e: _STATUS_RANK[e.status]) if entries else None
        feedback = next(
            (item for item in reversed(lead_state.feedback) if item.listing_id == listing_id),
            None,
        )
        liked = True if feedback and feedback.reaction == "liked" else (
            False if feedback and feedback.reaction == "rejected" else None
        )
        units.append(MatchedUnit(
            listing_id=listing_id,
            plan_id=best.plan_id if best else None,
            affordability=best.status if best else "unknown",
            liked=liked,
        ))
    return units


_TRIGGER_AR = {
    "human_request": "العميل طلب يكلم حد من الفريق",
    "hot_visit_or_reserve": "العميل طلب معاينة أو حجز",
    "repeat_visit": "العميل طلب معاينة أكتر من مرة",
    "sensitive_topic": "العميل سأل في موضوع محتاج موظف (خصم أو عقد)",
    "ai_failure": "المساعد محتاج مساعدة",
}
_TIMELINE_AR = {"0-3m": "خلال ٣ شهور", "3-12m": "من ٣ لـ ١٢ شهر", "12m+": "بعد أكتر من سنة"}
_PURPOSE_AR = {"live": "للسكن", "invest": "للاستثمار"}
_FIT_AR = {"fit": "مناسبة لميزانيته", "tight": "على الحد", "not_fit": "أعلى من ميزانيته"}


def _egp(value: float) -> str:
    return f"{int(value):,} جنيه"


def build_summary(confirmed: ConfirmedSlots, units: list[MatchedUnit], trigger: str,
                  open_questions: list[str]) -> str | None:
    """Rule-based summary for the broker (no LLM): only confirmed values and shown units.

    Every number in it is a value the customer confirmed or a count of shown cards.
    """
    parts: list[str] = []
    if confirmed.areas:
        names = "، ".join(AREA_LABELS_AR.get(a, a) for a in confirmed.areas)
        parts.append(f"بيدور على وحدة في {names}")
    if confirmed.down_payment_available_egp is not None:
        parts.append(f"مقدمه المتاح {_egp(confirmed.down_payment_available_egp)}")
    if confirmed.monthly_capacity_egp is not None:
        parts.append(f"يقدر يدفع قسط {_egp(confirmed.monthly_capacity_egp)} في الشهر")
    if confirmed.budget_total_egp is not None:
        parts.append(f"ميزانيته الكلية {_egp(confirmed.budget_total_egp)} (كاش)")
    if confirmed.timeline:
        parts.append(f"ناوي يشتري {_TIMELINE_AR.get(confirmed.timeline, confirmed.timeline)}")
    if confirmed.purpose:
        parts.append(_PURPOSE_AR.get(confirmed.purpose, confirmed.purpose))
    if not parts and not units and trigger not in _TRIGGER_AR:
        return None  # nothing known yet: no summary rather than an empty one
    sentences = ["العميل " + "، ".join(parts) + "."] if parts else []
    if units:
        counts: dict[str, int] = {}
        for unit in units:
            counts[unit.affordability] = counts.get(unit.affordability, 0) + 1
        detail = "، ".join(f"{n} {_FIT_AR[status]}" for status, n in counts.items()
                           if status in _FIT_AR)
        sentences.append(f"عدد الوحدات اللي اتعرضت عليه: {len(units)}"
                         + (f" ({detail})" if detail else "") + ".")
    if trigger in _TRIGGER_AR:
        sentences.append(f"سبب التحويل: {_TRIGGER_AR[trigger]}.")
    if open_questions:
        sentences.append(f"المعلومات اللي لسه ناقصة: {len(open_questions)}.")
    return " ".join(sentences) or None


def build_lead_brief(state: Mapping[str, Any]) -> LeadBrief:
    """Build a broker brief from fields already present in graph state only."""
    lead_state = state.get("lead_state")
    if not isinstance(lead_state, LeadState):
        raise TypeError("handoff requires a LeadState")
    slots = lead_state.slots
    confirmed = ConfirmedSlots(
        areas=slots.areas.value if slots.areas.confirmed else None,
        down_payment_available_egp=(
            slots.down_payment_available_egp.value if slots.down_payment_available_egp.confirmed else None
        ),
        monthly_capacity_egp=(
            slots.monthly_capacity_egp.value if slots.monthly_capacity_egp.confirmed else None
        ),
        timeline=slots.timeline.value if slots.timeline.confirmed else None,
        purpose=slots.purpose.value if slots.purpose.confirmed else None,
        budget_total_egp=(
            slots.budget_total_egp.value if slots.budget_total_egp.confirmed else None
        ),
    )
    unconfirmed = [
        name for name in Slots.model_fields
        if (slot := getattr(slots, name)).value is not None and not slot.confirmed
    ]
    # A cash buyer (confirmed total budget) needs no down payment or installment.
    cash = confirmed.budget_total_egp is not None
    missing_required = [
        question for name, question in _OPEN_QUESTIONS
        if (not getattr(slots, name).confirmed or getattr(slots, name).value is None)
        and not (cash and name in _INSTALLMENT_FIELDS)
    ]
    shown = [*lead_state.shown_listing_ids, *(state.get("card_listing_ids", []) or [])]
    matched = matched_units_for(lead_state, shown)
    trigger = _trigger(state, lead_state)

    return LeadBrief(
        lead_id=lead_state.lead_id,
        trigger=trigger,
        band=lead_state.score.band,
        score=lead_state.score.value,
        reasons=list(lead_state.score.reasons),
        confirmed=confirmed,
        unconfirmed=unconfirmed,
        matched_units=matched,
        open_questions=missing_required,
        summary_text=build_summary(confirmed, matched, trigger, missing_required),
    )


def handoff_node(
    state: Mapping[str, Any], *, lead_store: Any | None = None
) -> dict[str, Any]:
    """Persist the broker brief and stage the customer-facing handoff message."""
    lead_state = state.get("lead_state")
    if not isinstance(lead_state, LeadState):
        return dict(state)
    brief = build_lead_brief(state)
    pending = lead_state.model_copy(update={
        "mode": Mode.HANDOFF_PENDING,
        "handoff": lead_state.handoff.model_copy(update={
            "trigger": brief.trigger,
            "at": lead_state.handoff.at or datetime.now(UTC),
        }),
    })
    store = lead_store if lead_store is not None else get_deps().lead_store
    # The real store requires the lead row to exist before saving a handoff.
    store.upsert_from_state(pending)
    store.save_handoff(brief)
    updated = dict(state)
    updated.update({
        "lead_state": pending,
        "lead_brief": brief,
        "reply_text": CUSTOMER_HANDOFF_MESSAGE,
        "card_listing_ids": list(state.get("card_listing_ids", [])),
    })
    return updated


def handoff_interrupt_node(state: Mapping[str, Any], *, lead_store: Any | None = None) -> dict[str, Any]:
    """Pause for broker takeover, then mark the conversation human-active."""
    brief = state.get("lead_brief")
    if not isinstance(brief, LeadBrief):
        return dict(state)
    broker_response = interrupt(brief)
    lead_state = state.get("lead_state")
    if not isinstance(lead_state, LeadState):
        return dict(state)
    broker_id = broker_response.get("broker_id") if isinstance(broker_response, Mapping) else broker_response
    active = lead_state.model_copy(update={"mode": Mode.HUMAN_ACTIVE})
    store = lead_store if lead_store is not None else get_deps().lead_store
    store.upsert_from_state(active)
    updated = dict(state)
    updated.update({"lead_state": active, "broker_id": broker_id})
    return updated
