"""Structured slot extraction with code-based financial number normalization."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from typing import Any

from pydantic import ValidationError

from app.agent.llm import chat
from app.agent.normalize import load_synonyms, normalize_area, normalize_text
from app.contracts import Failures, Intent, LeadState, SlotPatch

TOOL_NAME = "extract_slots"

_SYSTEM_PROMPT = """أنت مستخرج بيانات لمساعد عقاري مصري. استخرج فقط ما قاله العميل صراحةً في رسالته الحالية.
أعد نية واحدة من قيم العقد: search أو info أو compare أو visit_or_reserve أو human_request أو objection أو off_topic.
الزيارة أو الحجز يصنفان visit_or_reserve. اطلب الوسيط يصنف human_request.
المناطق تكون IDs معروفة مثل new_cairo أو sheikh_zayed، ولا تخمن منطقة غير مذكورة.
لا تحسب ولا تكتب أي مبلغ. اترك down_payment_available_egp وmonthly_capacity_egp وbudget_total_egp بقيمة null؛ سيستخرجها كود Python من النص.
اجعل أي خانة غير مذكورة null. لا تضف بيانات من المعرفة العامة أو من أمثلة التدريب.
"""

_FEW_SHOTS: tuple[tuple[str, dict[str, Any]], ...] = (
    (
        "معايا مليون ونص مقدم والقسط ميزيدش عن 30 ألف",
        {
            "intent": "search",
            "areas": None,
            "down_payment_available_egp": None,
            "monthly_capacity_egp": None,
            "budget_total_egp": None,
        },
    ),
    (
        "ممكن أعرف تفاصيل الوحدات في التجمع؟",
        {
            "intent": "info",
            "areas": ["new_cairo"],
            "down_payment_available_egp": None,
            "monthly_capacity_egp": None,
            "budget_total_egp": None,
        },
    ),
    (
        "القسط عالي عليا ومش مناسب",
        {
            "intent": "objection",
            "areas": None,
            "down_payment_available_egp": None,
            "monthly_capacity_egp": None,
            "budget_total_egp": None,
        },
    ),
    (
        "عايز أزور الوحدة الأسبوع الجاي",
        {
            "intent": "visit_or_reserve",
            "areas": None,
            "down_payment_available_egp": None,
            "monthly_capacity_egp": None,
            "budget_total_egp": None,
        },
    ),
)

_EMAIL_RE = re.compile(r"(?i)\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b")
_EGYPTIAN_MOBILE_RE = re.compile(
    r"(?<!\d)(?:(?:\+?20|0020)[\s-]*)?1[0125](?:[\s-]?\d){8}(?!\d)"
)
_INTRODUCED_NAME_RE = re.compile(
    r"(?i)(?P<prefix>اسمي|my\s+name\s+is|i\s+am)\s+"
    r"(?P<name>[A-Za-z][A-Za-z'-]*|[\u0600-\u06ff]+)"
)

_NUMBER = r"\d+(?:,\d{3})*(?:\.\d+)?"
_NUMBER_WORD = (
    r"واحده?|واحدة|اتنين|اثنين|تلاته?|ثلاثه?|اربعه?|اربع|خمسه?|خمس|"
    r"سته?|ستة|سبعه?|سبع|تمانيه?|ثمانيه?|تسعه?|تسع|عشره?|عشرة"
)
_UNIT = (
    r"مليونين|مليون(?:ين)?|ملايين|million(?:s)?|"
    r"الفين|الاف|الف|thousand(?:s)?|k|m|alf"
)
_FRACTION = r"نص|نصف|ربع|half|quarter"
_AMOUNT_RE = re.compile(
    rf"(?P<fraction_before>{_FRACTION})\s*(?P<unit_after>{_UNIT})\b"
    rf"|(?P<unit_before>{_UNIT})\s*(?:و\s*)?(?P<fraction_after>{_FRACTION})\b"
    rf"|(?P<word_unit_number>{_NUMBER}|{_NUMBER_WORD})\s*(?P<unit>{_UNIT})"
    rf"(?:\s*(?:و\s*)?(?P<fraction>{_FRACTION}))?\b"
    rf"|(?P<bare_unit>{_UNIT})\b"
    rf"|(?P<plain_number>{_NUMBER}|{_NUMBER_WORD})\b",
    re.IGNORECASE,
)

_WORD_NUMBERS = {
    "واحد": 1,
    "واحدة": 1,
    "اتنين": 2,
    "اثنين": 2,
    "تلاته": 3,
    "ثلاثه": 3,
    "اربعه": 4,
    "اربع": 4,
    "خمسه": 5,
    "خمس": 5,
    "سته": 6,
    "ستة": 6,
    "سبعه": 7,
    "سبع": 7,
    "تمانيه": 8,
    "ثمانيه": 8,
    "تسعه": 9,
    "تسع": 9,
    "عشره": 10,
    "عشرة": 10,
}

_DOWN_TERMS = re.compile(
    r"مقدم|دفعه\s+اولى|down\s*payment|downpayment|mogdam|mo2adam|mo2adem",
    re.IGNORECASE,
)
_MONTHLY_TERMS = re.compile(
    r"قسط|اقساط|شهري|كل\s+شهر|installment|monthly|2est|shahri|shahry",
    re.IGNORECASE,
)
_BUDGET_TERMS = re.compile(r"ميزانيه|budget|اجمالي|total\s+budget|بسعر", re.IGNORECASE)
_KNOWN_AREA_IDS = frozenset(load_synonyms().values())


def _redact_prompt_pii(text: str) -> str:
    """Mask common contact details and explicitly introduced names before prompting."""
    safe = _EMAIL_RE.sub("[REDACTED]", text)
    safe = _EGYPTIAN_MOBILE_RE.sub("[REDACTED]", safe)
    return _INTRODUCED_NAME_RE.sub(lambda match: f"{match['prefix']} [REDACTED]", safe)


def _unit_scale(unit: str) -> float:
    value = (normalize_text(unit) or unit).casefold()
    if value in {"مليون", "ملايين", "million", "millions", "m"}:
        return 1_000_000
    if value == "مليونين":
        return 2_000_000
    if value in {"الف", "الاف", "thousand", "thousands", "k", "alf"}:
        return 1_000
    if value == "الفين":
        return 2_000
    return 1


def _number_value(value: str) -> float:
    cleaned = normalize_text(value) or value
    cleaned = cleaned.replace(",", "")
    if cleaned in _WORD_NUMBERS:
        return float(_WORD_NUMBERS[cleaned])
    return float(cleaned)


def _fraction_value(value: str | None) -> float:
    if value is None:
        return 0.0
    normalized = (normalize_text(value) or value).casefold()
    return 0.25 if normalized in {"ربع", "quarter"} else 0.5


def _amount_value(match: re.Match[str]) -> tuple[float, bool]:
    groups = match.groupdict()
    if groups["fraction_before"]:
        return _fraction_value(groups["fraction_before"]) * _unit_scale(groups["unit_after"]), True
    if groups["unit_before"]:
        unit = (normalize_text(groups["unit_before"]) or groups["unit_before"]).casefold()
        base = 2_000_000 if unit == "مليونين" else 2_000 if unit == "الفين" else _unit_scale(unit)
        return (base + _fraction_value(groups["fraction_after"]) * base), True
    if groups["word_unit_number"]:
        base = _number_value(groups["word_unit_number"]) * _unit_scale(groups["unit"])
        return base + _fraction_value(groups["fraction"]) * _unit_scale(groups["unit"]), True
    if groups["bare_unit"]:
        unit = (normalize_text(groups["bare_unit"]) or groups["bare_unit"]).casefold()
        if unit == "مليونين":
            return 2_000_000, True
        if unit == "الفين":
            return 2_000, True
        return _unit_scale(unit), True
    if groups["plain_number"]:
        return _number_value(groups["plain_number"]), False
    raise ValueError("unrecognized amount expression")


def _financial_kind(text: str, start: int, end: int, has_unit: bool) -> str | None:
    nearby_start = max(0, start - 55)
    nearby_end = min(len(text), end + 55)
    nearby = text[nearby_start:nearby_end]
    center = (start + end) / 2
    candidates: list[tuple[float, str]] = []
    for kind, pattern in (
        ("down_payment_available_egp", _DOWN_TERMS),
        ("monthly_capacity_egp", _MONTHLY_TERMS),
        ("budget_total_egp", _BUDGET_TERMS),
    ):
        for marker in pattern.finditer(nearby):
            marker_center = nearby_start + (marker.start() + marker.end()) / 2
            candidates.append((abs(center - marker_center), kind))
    if candidates:
        return min(candidates)[1]
    return "budget_total_egp" if has_unit else None


def extract_financial_values(user_text: str) -> dict[str, float | None]:
    """Parse explicit customer money expressions in Python, never with the LLM."""
    normalized = normalize_text(user_text) or ""
    values: dict[str, float | None] = {
        "down_payment_available_egp": None,
        "monthly_capacity_egp": None,
        "budget_total_egp": None,
    }
    for match in _AMOUNT_RE.finditer(normalized):
        amount, has_unit = _amount_value(match)
        kind = _financial_kind(normalized, match.start(), match.end(), has_unit)
        if kind is not None:
            values[kind] = amount
    return values


def _tool_definition() -> dict[str, Any]:
    return {
        "type": "function",
        "function": {
            "name": TOOL_NAME,
            "description": "Extract customer-confirmed non-numeric preferences and intent.",
            "parameters": SlotPatch.model_json_schema(),
        },
    }


def _messages(user_text: str, retry_error: str | None = None) -> list[dict[str, str]]:
    messages: list[dict[str, str]] = [{"role": "system", "content": _SYSTEM_PROMPT}]
    for example, result in _FEW_SHOTS:
        messages.append({"role": "user", "content": example})
        messages.append({"role": "assistant", "content": json.dumps(result, ensure_ascii=False)})
    if retry_error:
        messages.append(
            {
                "role": "system",
                "content": (
                    "المحاولة السابقة لم تنتج SlotPatch صالحًا. سبب التحليل: "
                    f"{retry_error}. أعد المحاولة مرة واحدة وأخرج الأداة المطلوبة فقط."
                ),
            }
        )
    messages.append({"role": "user", "content": _redact_prompt_pii(user_text)})
    return messages


def _response_patch(response: Any) -> SlotPatch:
    if not isinstance(response, Mapping):
        raise TypeError("LLM response is not an object")
    arguments: Any = None
    for call in response.get("tool_calls") or []:
        if call.get("name") == TOOL_NAME:
            arguments = call.get("arguments")
            break
    if arguments is None:
        content = response.get("content")
        if not isinstance(content, str) or not content.strip():
            raise ValueError("LLM response has no extraction tool call or JSON content")
        arguments = json.loads(content)
    if not isinstance(arguments, Mapping):
        raise TypeError("extraction arguments are not a JSON object")
    raw = dict(arguments)
    if raw.get("intent") == "visit":
        raw["intent"] = Intent.VISIT_OR_RESERVE
    patch = SlotPatch.model_validate(raw)
    if patch.areas:
        areas: list[str] = []
        for area in patch.areas:
            canonical = normalize_area(area)
            if canonical is not None:
                areas.append(canonical)
            elif area in _KNOWN_AREA_IDS:
                areas.append(area)
        patch = patch.model_copy(update={"areas": areas or None})
    return patch


def _extract_with_retry(user_text: str) -> tuple[SlotPatch, bool]:
    retry_error: str | None = None
    for attempt in range(2):
        try:
            response = chat(_messages(user_text, retry_error), tools=[_tool_definition()])
            patch = _response_patch(response)
            # Numeric fields from the model are ignored. Python parses them from the
            # original customer text after Arabic digit and phrase normalization.
            financial = extract_financial_values(user_text)
            patch = patch.model_copy(update=financial)
            return patch, False
        except Exception as error:  # noqa: BLE001
            if attempt == 1:
                return SlotPatch(), True
            retry_error = _safe_error_summary(error)
    return SlotPatch(), True


def _safe_error_summary(error: Exception) -> str:
    """Describe the parsing issue without echoing model values or customer text."""
    if isinstance(error, json.JSONDecodeError):
        return f"JSONDecodeError: {error.msg} at line {error.lineno}, column {error.colno}"
    if isinstance(error, ValidationError):
        issues = "; ".join(
            f"{'.'.join(str(part) for part in item['loc'])}: {item['type']}"
            for item in error.errors(include_input=False)
        )
        return f"ValidationError: {issues or 'invalid structured fields'}"
    if isinstance(error, ValueError):
        # ValueErrors here come from the local response-shape checks and contain no input.
        return f"ValueError: {_redact_prompt_pii(str(error))[:200]}"
    return f"{type(error).__name__}: response parsing or service call failed"


def extract_slot_patch(user_text: str) -> SlotPatch:
    """Extract one structured patch, retrying a malformed response exactly once."""
    patch, _failed = _extract_with_retry(user_text)
    return patch


def extract_node(state: Mapping[str, Any]) -> dict[str, Any]:
    """LangGraph node: add a patch while preserving all unrelated conversation state."""
    text = str(state.get("user_text", state.get("text", "")))
    patch, failed = _extract_with_retry(text)
    updated = dict(state)
    updated["slot_patch"] = patch
    if failed and isinstance(state.get("lead_state"), LeadState):
        lead_state = state["lead_state"]
        failures = lead_state.failures.model_copy(
            update={"extraction_retries": lead_state.failures.extraction_retries + 1}
        )
        updated["lead_state"] = lead_state.model_copy(update={"failures": failures})
    elif failed and isinstance(state.get("failures"), Failures):
        failures = state["failures"]
        updated["failures"] = failures.model_copy(
            update={"extraction_retries": failures.extraction_retries + 1}
        )
    return updated
