"""Missing-slot selection and one-question Egyptian Arabic prompt generation."""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

from app.agent.llm import chat
from app.agent.normalize import normalize_text
from app.contracts import LeadState, Slots

_FALLBACKS = {
    "area": "تحب تدور في أنهي منطقة؟",
    "down_payment": "إيه المقدم المناسب ليك؟",
    "monthly": "إيه القسط الشهري المناسب ليك؟",
    "timeline": "ناوي تشتري إمتى؟",
    "purpose": "الوحدة هتكون للسكن ولا للاستثمار؟",
}
_SLOT_LABELS = {
    "area": "المنطقة المناسبة",
    "down_payment": "المقدم المتاح",
    "monthly": "القسط الشهري المناسب",
    "timeline": "ميعاد الشراء المتوقع",
    "purpose": "استخدام الوحدة للسكن أو الاستثمار",
}
_SLOT_TOPIC_MARKERS = {
    "area": re.compile(r"منطقه|فين|تدور|المكان|area|where", re.IGNORECASE),
    "down_payment": re.compile(r"مقدم|دفعه اولى|المبلغ|down\s*payment", re.IGNORECASE),
    "monthly": re.compile(r"قسط|شهري|installment|monthly", re.IGNORECASE),
    "timeline": re.compile(r"امتى|متى|ناوي|ميعاد|وقت|timeline", re.IGNORECASE),
    "purpose": re.compile(r"سكن|استثمار|استخدام|الغرض|purpose", re.IGNORECASE),
}
_DIGIT_RE = re.compile(r"[0-9\u0660-\u0669\u06f0-\u06f9]")


def _is_filled(slot: Any, *, require_collection_value: bool = False) -> bool:
    if slot is None or not slot.confirmed or slot.value is None:
        return False
    if require_collection_value and not slot.value:
        return False
    return True


def select_missing_slot(slots_or_state: Slots | LeadState) -> str | None:
    """Choose the first unconfirmed or empty slot in the specified fixed order."""
    slots = slots_or_state.slots if isinstance(slots_or_state, LeadState) else slots_or_state
    ordered = (
        ("area", slots.areas, True),
        ("down_payment", slots.down_payment_available_egp, False),
        ("monthly", slots.monthly_capacity_egp, False),
        ("timeline", slots.timeline, False),
        ("purpose", slots.purpose, False),
    )
    for name, slot, is_collection in ordered:
        if not _is_filled(slot, require_collection_value=is_collection):
            return name
    return None


def _fallback_question(slot: str) -> str:
    return _FALLBACKS[slot]


def generate_question(slot: str) -> str:
    """Ask the LLM to phrase one short question about a Python-selected slot."""
    if slot not in _SLOT_LABELS:
        raise ValueError(f"unsupported missing slot: {slot}")
    try:
        response = chat(
            [
                {
                    "role": "system",
                    "content": (
                        "اكتب سؤالًا واحدًا قصيرًا وطبيعيًا باللهجة المصرية عن الخانة المحددة فقط. "
                        "لا تسأل عن أي خانة أخرى، ولا تذكر أرقامًا أو مبالغ أو تفاصيل غير معطاة. "
                        "أخرج نص السؤال فقط وينبغي أن ينتهي بعلامة استفهام واحدة."
                    ),
                },
                {"role": "user", "content": f"الخانة المطلوب السؤال عنها: {_SLOT_LABELS[slot]}"},
            ]
        )
        question = response.get("content") if isinstance(response, Mapping) else None
        if not isinstance(question, str):
            return _fallback_question(slot)
        question = question.strip().strip("\"' «»")
        marks = question.count("؟") + question.count("?")
        normalized_question = (normalize_text(question) or question).casefold()
        if (
            marks != 1
            or _DIGIT_RE.search(question)
            or not _SLOT_TOPIC_MARKERS[slot].search(normalized_question)
            or len(question) > 180
        ):
            return _fallback_question(slot)
        return question
    except Exception:
        return _fallback_question(slot)


def ask_node(state: Mapping[str, Any]) -> dict[str, Any]:
    """LangGraph node that asks exactly one question for the first missing slot."""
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

    question = generate_question(selected)
    result["question"] = question
    result["reply_text"] = question
    attempts = state.get("asking_attempts", 0)
    result["asking_attempts"] = (attempts if isinstance(attempts, int) else 0) + 1
    return result
