"""State-only lead brief construction and interruptible human handoff."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timezone
from typing import Any

from langgraph.types import interrupt

from app.agent.deps import get_deps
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
CUSTOMER_HANDOFF_MESSAGE = "هوصلك بمستشار من الفريق خلال..."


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


def build_lead_brief(state: Mapping[str, Any]) -> LeadBrief:
    """Build a broker brief from fields already present in graph state only."""
    lead_state = state.get("lead_state")
    if not isinstance(lead_state, LeadState):
        raise ValueError("handoff requires a LeadState")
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
    )
    unconfirmed = [
        name for name in Slots.model_fields
        if (slot := getattr(slots, name)).value is not None and not slot.confirmed
    ]
    missing_required = [
        question for name, question in _OPEN_QUESTIONS
        if not getattr(slots, name).confirmed or getattr(slots, name).value is None
    ]
    shown = set(state.get("card_listing_ids", []) or []) | set(lead_state.shown_listing_ids)
    matched: list[MatchedUnit] = []
    seen: set[tuple[str, str]] = set()
    for entry in lead_state.affordability:
        key = (entry.listing_id, entry.plan_id)
        if entry.listing_id not in shown or key in seen:
            continue
        seen.add(key)
        feedback = next(
            (item for item in reversed(lead_state.feedback) if item.listing_id == entry.listing_id),
            None,
        )
        liked = True if feedback and feedback.reaction == "liked" else (
            False if feedback and feedback.reaction == "rejected" else None
        )
        matched.append(MatchedUnit(
            listing_id=entry.listing_id,
            plan_id=entry.plan_id,
            affordability=entry.status,
            liked=liked,
        ))

    return LeadBrief(
        lead_id=lead_state.lead_id,
        trigger=_trigger(state, lead_state),
        band=lead_state.score.band,
        score=lead_state.score.value,
        reasons=list(lead_state.score.reasons),
        confirmed=confirmed,
        unconfirmed=unconfirmed,
        matched_units=matched,
        open_questions=missing_required,
        # Summary is optional in the contract. Leaving it empty avoids adding any
        # claim that cannot be tied directly to this state.
        summary_text=None,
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
            "at": lead_state.handoff.at or datetime.now(timezone.utc),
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
