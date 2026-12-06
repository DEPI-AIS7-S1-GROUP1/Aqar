"""Messages outside the assistant's job: off-topic questions, greetings and thanks.

Checked before routing, with keyword rules (no LLM call) and, after extraction, the
extractor's ``off_topic`` intent. These turns get a fixed reply built here and end the
turn: no RAG, no LLM, and no change to slots, score or the guard fallback counter.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

from app.agent.normalize import normalize_text
from app.contracts import Intent, SlotPatch

OFF_TOPIC = "off_topic"
GREETING = "greeting"
THANKS = "thanks"

OFF_TOPIC_REPLY = (
    "أنا مساعد AqarAI، متخصص في العقارات بس 🏠 أقدر أساعدك تلاقي وحدة مناسبة، "
    "أو أجاوبك عن المناطق والمطورين وخطط السداد. تحب نبدأ بإيه؟"
)
GREETING_REPLY = "أهلاً بيك! 👋 تحب أساعدك تلاقي وحدة مناسبة، ولا عندك سؤال عن منطقة أو مطور؟"
THANKS_REPLY = "العفو! 😊 لو محتاج أي حاجة تانية عن الوحدات أو المناطق، أنا موجود."
REPLIES = {OFF_TOPIC: OFF_TOPIC_REPLY, GREETING: GREETING_REPLY, THANKS: THANKS_REPLY}


def _norm(words: tuple[str, ...]) -> frozenset[str]:
    return frozenset((normalize_text(w) or "").casefold() for w in words if w)


# Property, places, developers, payment plans, talking to a broker. Any of these makes
# the message in scope, even with an off-topic word ("البنك الأهلي بيقسط؟").
_IN_SCOPE = _norm((
    "شقة", "شقق", "شقه", "وحدة", "وحدات", "فيلا", "فلل", "دوبلكس", "شاليه", "ستوديو",
    "تاون", "توين", "بنتهاوس", "عقار", "عقارات", "كمبوند", "كمباوند", "سكن", "سكني",
    "ايجار", "إيجار", "شراء", "اشتري", "أشتري", "بيع", "مقدم", "قسط", "أقساط", "اقساط",
    "تقسيط", "سداد", "سعر", "أسعار", "اسعار", "متر", "ميزانية", "ميزانيتي", "تمويل",
    "بنك", "استثمار", "تسليم", "حجز", "احجز", "معاينة", "مطور", "المطور", "منطقة", "مناطق",
    "التجمع", "زايد", "أكتوبر", "اكتوبر", "العاصمة", "الساحل", "المعادي", "مستقبل",
    "الشروق", "العبور", "سوديك", "sodic", "بالم", "ماونتن", "أوراسكوم", "اوراسكوم",
    "طلعت", "تطوير", "هايد", "مدارس", "مدرسة", "مواصلات", "أمان", "امان", "خدمات",
    "نادي", "وسيط", "مستشار", "الفريق", "موظف", "apartment", "villa", "compound",
    "property", "rent", "installment",
))
# Clearly not about property: sports, cooking, coding, politics, writing tasks, chat.
_OFF_TOPIC = _norm((
    "كورة", "كوره", "ماتش", "مباراة", "الدوري", "الأهلي", "الاهلي", "الزمالك", "ميسي",
    "رونالدو", "صلاح", "football", "soccer",
    "وصفة", "وصفه", "طبخ", "أطبخ", "اطبخ", "أكلة", "اكلة", "مكرونة", "كيكة", "recipe",
    "كود", "بايثون", "برمجة", "جافا", "python", "javascript", "code", "coding",
    "رئيس", "انتخابات", "سياسة", "ترامب", "بايدن", "politics", "president",
    "ايميل", "إيميل", "email", "قصيدة", "شعر", "نكتة", "joke", "فيلم", "مسلسل", "أغنية",
    "اغنية", "الطقس", "weather",
))
_GREETINGS = _norm((
    "أهلا", "أهلاً", "اهلا", "مرحبا", "مرحباً", "هاي", "هلو", "السلام", "سلام", "صباح",
    "مساء", "ازيك", "إزيك", "hi", "hello", "hey",
))
_THANKS = _norm(("شكرا", "شكراً", "متشكر", "متشكرين", "ميرسي", "تسلم", "thanks", "thank"))
# Words that may stand next to a greeting or thanks without making it a request.
# "تمام" / "ماشي" are not here: after a question they confirm a slot.
_FILLERS = _norm((
    "جزيلا", "جزيلاً", "ليك", "ليكي", "اوي", "أوي", "خالص", "يا", "عليكم", "الخير",
    "النور", "كتير", "جدا", "جداً", "you", "so", "much", "very", "there",
))
_PREFIXES = ("وال", "بال", "لل", "ال", "و", "ب")


def _tokens(text: str) -> list[str]:
    cleaned = (normalize_text(text or "") or "").casefold()
    return re.findall(r"\w+", cleaned)


def _has(tokens: list[str], words: frozenset[str]) -> bool:
    for token in tokens:
        if token in words:
            return True
        for prefix in _PREFIXES:
            if token.startswith(prefix) and token[len(prefix):] in words:
                return True
    return False


def classify_message(text: str | None) -> str | None:
    """off_topic, greeting, thanks, or None for everything the agent should handle."""
    tokens = _tokens(text or "")
    if not tokens:
        return None
    if _has(tokens, _IN_SCOPE):
        return None
    if _has(tokens, _OFF_TOPIC):
        return OFF_TOPIC
    small = _GREETINGS | _THANKS | _FILLERS
    if all(_has([t], small) for t in tokens):
        if _has(tokens, _THANKS):
            return THANKS
        if _has(tokens, _GREETINGS):
            return GREETING
    return None


def is_in_scope(text: str | None) -> bool:
    return _has(_tokens(text or ""), _IN_SCOPE)


def extractor_says_off_topic(state: Mapping[str, Any]) -> bool:
    """The extractor labelled the message off_topic, and it gives no slot value."""
    patch = state.get("slot_patch")
    if not isinstance(patch, SlotPatch):
        return False
    intent = getattr(patch.intent, "value", patch.intent)
    if intent != Intent.OFF_TOPIC.value:
        return False
    if any(value is not None for name, value in patch if name != "intent"):
        return False
    from app.agent.nodes.router import is_place_question

    text = state.get("user_text", "")
    return not is_in_scope(text) and not is_place_question(text)


def scope_node(state: Mapping[str, Any]) -> dict[str, Any]:
    """Fixed reply; the lead state and the fallback counter are left as they were."""
    kind = classify_message(state.get("user_text")) or OFF_TOPIC
    updated = dict(state)
    updated.update({
        "reply_text": REPLIES[kind],
        "card_listing_ids": [],
        "sources": None,
        "route": kind,
        # Keep last turn's question pending: "ايوه" after a greeting still answers it.
        "ask_slot": state.get("asked_slot"),
    })
    return updated
