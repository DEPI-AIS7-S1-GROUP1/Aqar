"""Deterministic conversation routing with explicit priority ordering."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from app.agent.normalize import normalize_text
from app.contracts import Band, Intent, LeadState, SlotPatch, Slots

HANDOFF = "handoff"
MATCH = "match"
ANSWER = "answer"
ASK = "ask"


def _intent_value(intent: Any) -> str | None:
    if isinstance(intent, Intent):
        return intent.value
    return str(intent) if intent is not None else None


def _confirmed(value: Any) -> bool:
    return bool(value is not None and value.confirmed and value.value is not None)


def _gives_slot_value(patch: Any) -> bool:
    if not isinstance(patch, SlotPatch):
        return False
    return any(value is not None for name, value in patch if name != "intent")


# Words that make a message a question about a place or a developer (normalized:
# أ/إ/آ -> ا, ة -> ه). "سمعه" is سمعة, "امنه" is آمنة.
_QUESTION_CUES = tuple(
    normalize_text(word) or ""
    for word in (
        "كويس", "كويسة", "رأيك", "رايك", "مناسب", "مناسبة", "أمان", "آمنة", "امان",
        "مدارس", "خدمات", "مواصلات", "بتسلم", "بيسلم", "سمعة", "احكيلي", "إحكيلي",
        "عن شركة", "عن المطور",
    )
)
# A question that asks for units ("عندكم شقق أرخص؟") is a search, not a place question.
_UNIT_REQUEST = tuple(
    normalize_text(word) or ""
    for word in ("شقة", "شقق", "وحدة", "وحدات", "فيلا", "فلل", "وريني", "أرخص", "ارخص")
)


def is_place_question(text: str | None) -> bool:
    """A question about a place or a developer, from the customer's own words.

    It ends with ؟ or ?, or holds an opinion/facts cue (كويسة، رأيك، مدارس، بتسلم...),
    and it is not a request for units.
    """
    cleaned = normalize_text(text or "") or ""
    if not cleaned:
        return False
    asks = cleaned.rstrip(" .!").endswith(("؟", "?"))
    has_cue = any(cue and cue in cleaned for cue in _QUESTION_CUES)
    wants_units = any(word and word in cleaned for word in _UNIT_REQUEST) and not has_cue
    return (asks or has_cue) and not wants_units


def _changes_slots(state: Mapping[str, Any], patch: Any, slots: Slots) -> bool:
    """Did this message change a slot (new area, new amount, a confirmation)?

    The validate node records ``changed_slots``. Without it (direct calls), a patch
    value counts as a change unless it equals the slot's confirmed value.
    """
    if "changed_slots" in state:
        return bool(state.get("changed_slots"))
    if not isinstance(patch, SlotPatch):
        return False
    for name, value in patch:
        if name == "intent" or value is None:
            continue
        slot = getattr(slots, name, None)
        if slot is None or not slot.confirmed or slot.value != value:
            return True
    return False


def _asking_attempts(state: Mapping[str, Any]) -> int:
    for key in ("asking_attempts", "ask_attempts"):
        value = state.get(key)
        if isinstance(value, int) and not isinstance(value, bool):
            return value
    return 0


def _is_hot_eligible(lead_state: LeadState) -> bool:
    if lead_state.score.band != Band.HOT:
        return False
    if any(entry.status == "not_fit" for entry in lead_state.affordability):
        return False
    timeline = lead_state.slots.timeline
    return not (timeline.confirmed and timeline.value == "12m+")


def route_conversation(
    state: LeadState | Mapping[str, Any],
    intent: Intent | str | None = None,
    *,
    sensitive_topic: bool = False,
    ai_failure: bool = False,
    asking_attempts: int | None = None,
) -> str:
    """Return one of handoff, match, answer or ask in the required priority order."""
    graph_state: Mapping[str, Any] = state if isinstance(state, Mapping) else {}
    lead_state = state if isinstance(state, LeadState) else graph_state.get("lead_state")
    if not isinstance(lead_state, LeadState):
        slots = graph_state.get("slots")
        if not isinstance(slots, Slots):
            slots = Slots()
        score = graph_state.get("score")
        lead_state = LeadState(
            conversation_id=str(graph_state.get("conversation_id", "unknown")),
            lead_id="router-state",
            slots=slots,
        )
        if score is not None and hasattr(score, "band"):
            lead_state.score = score

    patch = graph_state.get("slot_patch")
    resolved_intent = intent or graph_state.get("intent") or getattr(patch, "intent", None)
    intent_value = _intent_value(resolved_intent)
    attempts = asking_attempts if asking_attempts is not None else _asking_attempts(graph_state)

    is_sensitive = sensitive_topic or graph_state.get("sensitive_topic") is True
    flags = graph_state.get("flags", ())
    if isinstance(flags, (list, tuple, set)) and "sensitive_topic" in flags:
        is_sensitive = True
    is_ai_failure = ai_failure or graph_state.get("ai_failure") is True
    failure_flags = graph_state.get("failures")
    if isinstance(failure_flags, Mapping) and failure_flags.get("ai_failure"):
        is_ai_failure = True

    # Priority 1: HANDOFF
    if intent_value == Intent.HUMAN_REQUEST.value:
        return HANDOFF
    if intent_value == Intent.VISIT_OR_RESERVE.value and _is_hot_eligible(lead_state):
        return HANDOFF
    if is_sensitive or is_ai_failure:
        return HANDOFF
    if intent_value in {"visit", Intent.VISIT_OR_RESERVE.value} and attempts >= 2:
        return HANDOFF

    # Priority 2: ANSWER. A question or objection that gives no slot value is answered
    # from the guides, even after the slots are complete (e.g. "سوديك كويسة؟").
    # A message that gives a slot value is the customer answering our question (even
    # if extraction labelled it info), so it goes on to MATCH or ASK.
    if intent_value in {Intent.INFO.value, Intent.OBJECTION.value} and not _gives_slot_value(patch):
        return ANSWER
    # A question about a place or a developer that changes no slot is answered too,
    # whatever intent extraction gave it: "الشيخ زايد كويسة للعيلة؟" names the area
    # already confirmed, so it must not show the same cards again. A message with a
    # NEW area or new numbers changes a slot and keeps the slot flow below.
    text = graph_state.get("user_text", graph_state.get("text"))
    if is_place_question(text) and not _changes_slots(graph_state, patch, lead_state.slots):
        return ANSWER

    # Priority 3: MATCH. Installment path: down payment + monthly installment.
    # Cash path: a confirmed total budget (units priced within it), no installment.
    slots = lead_state.slots
    installments = (_confirmed(slots.down_payment_available_egp)
                    and _confirmed(slots.monthly_capacity_egp))
    if _confirmed(slots.areas) and bool(slots.areas.value) and (
        installments or _confirmed(slots.budget_total_egp)
    ):
        return MATCH

    # Priority 4: ASK
    return ASK


def route_node(state: Mapping[str, Any]) -> str:
    """LangGraph conditional-edge adapter."""
    return route_conversation(state)
