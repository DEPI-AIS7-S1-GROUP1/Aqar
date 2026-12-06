"""Strict response validation for numerical provenance and contact PII."""

from __future__ import annotations

import logging
import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

from app.contracts import LeadState

logger = logging.getLogger(__name__)

_DIGIT_TRANSLATION = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹", "01234567890123456789")
_NUMBER = re.compile(
    r"(?<!\d)[-+]?(?:\d{1,3}(?:[,٬]\d{3})+|\d+)(?:[.٫]\d+)?(?:[eE][-+]?\d+)?"
    # The scale word must end there: "2024 الفترة" is 2024, not 2024 ألف, and
    # "1996 making" is 1996, not 1996 million.
    r"(?:\s*(?:million|millions|m|thousand|thousands|k|مليون(?:ين|ات)?|ملايين|ألف|الف|آلاف|الاف)(?!\w))?",
    re.IGNORECASE,
)
_EMAIL = re.compile(r"(?i)\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b")
_PHONE = re.compile(
    r"(?<!\w)(?:\+?\d[\d٠-٩۰-۹() .-]{7,}\d)(?!\w)"
)
_PLACEHOLDER = re.compile(r"\{[^{}]*\}")
# Listing/plan IDs such as "SZ-005" or "NC-014" are references, not numeric facts.
# Currency codes are excluded so "EGP-5000000" is still read as an amount.
_ID_TOKEN = re.compile(r"(?<![\w-])(?!(?:EGP|LE|USD|EUR)-)[A-Z]{1,6}-\d{1,4}(?![\w-]|[,٬.٫]\d)")
_SCALE = {
    "million": Decimal(1_000_000), "millions": Decimal(1_000_000), "m": Decimal(1_000_000),
    "مليون": Decimal(1_000_000), "مليونين": Decimal(1_000_000), "ملايين": Decimal(1_000_000),
    "thousand": Decimal(1_000), "thousands": Decimal(1_000), "k": Decimal(1_000),
    "ألف": Decimal(1_000), "الف": Decimal(1_000), "آلاف": Decimal(1_000), "الاف": Decimal(1_000),
}
SAFE_FALLBACK = "معلش، مش قادر أأكد المعلومة دي دلوقتي. ممكن أوصلك بوسيط عقاري يساعدك؟"
# Used instead of SAFE_FALLBACK until HANDOFF_AFTER_FALLBACKS fallbacks in a row
# (respond node), so the customer is not offered a broker on every rejected reply.
NEUTRAL_FALLBACK = "معلش، مش قادر أأكد المعلومة دي دلوقتي. تحب تسألني عن حاجة تانية؟"
HANDOFF_AFTER_FALLBACKS = 2


@dataclass(frozen=True)
class GuardResult:
    """Validated text and a concise rejection reason, if rejected."""

    accepted: bool
    text: str
    reason: str | None = None
    token: str | None = None  # the offending number or placeholder, for logs only


def _decimal_expression(expression: str) -> Decimal | None:
    normalized = expression.translate(_DIGIT_TRANSLATION).replace(",", "").replace("٬", "").replace("٫", ".").strip()
    match = re.fullmatch(r"([-+]?[0-9]+(?:\.[0-9]+)?(?:[eE][-+]?[0-9]+)?)(?:\s*([A-Za-z]+|مليونين|مليون|ملايين|ألف|الف|آلاف|الاف))?", normalized, re.IGNORECASE)
    if not match:
        return None
    try:
        value = Decimal(match.group(1))
    except InvalidOperation:
        return None
    unit = match.group(2)
    if unit:
        value *= _SCALE.get(unit.casefold(), _SCALE.get(unit, Decimal(1)))
    return value.normalize()


def _confirmed_numbers(lead_state: LeadState | None) -> set[Decimal]:
    allowed: set[Decimal] = set()
    if lead_state is None:
        return allowed
    for field_name in lead_state.slots.__class__.model_fields:
        slot = getattr(lead_state.slots, field_name)
        if not slot.confirmed or slot.value is None:
            continue
        values = slot.value if isinstance(slot.value, list) else [slot.value]
        for value in values:
            if isinstance(value, (int, float, Decimal)) and not isinstance(value, bool):
                try:
                    allowed.add(Decimal(str(value)).normalize())
                except InvalidOperation:
                    continue
    return allowed


def _without_ids(text: str) -> str:
    return _ID_TOKEN.sub(" ", text)


def numbers_in(text: str) -> list[Decimal]:
    """Every numeric value the guard would read in ``text`` (IDs excluded)."""
    values: list[Decimal] = []
    for match in _NUMBER.finditer(_without_ids(sanitize_pii(str(text)))):
        value = _decimal_expression(match.group(0))
        if value is not None:
            values.append(value)
    return values


def log_rejection(verdict: GuardResult, where: str) -> None:
    """Log why a reply was rejected: the reason and the offending token only."""
    logger.warning("number guard rejected a reply in %s: reason=%s token=%r",
                   where, verdict.reason, verdict.token)


def sanitize_pii(text: str) -> str:
    """Remove email addresses and phone-like contact numbers from text."""
    without_email = _EMAIL.sub("[تم حذف بيانات التواصل]", text)
    return _PHONE.sub("[تم حذف بيانات التواصل]", without_email)


def validate_response(
    text: str,
    *,
    authorized_values: Iterable[int | float | Decimal] = (),
    lead_state: LeadState | None = None,
) -> GuardResult:
    """Reject unresolved placeholders and every number without authorized provenance.

    Numeric values from resolved placeholders are passed explicitly in
    ``authorized_values``. Confirmed numeric customer slots are always authorized.
    PII is removed before number scanning so contact numbers cannot leak or masquerade
    as response facts.
    """
    cleaned = sanitize_pii(str(text))
    placeholder = _PLACEHOLDER.search(cleaned)
    if placeholder:
        return GuardResult(False, cleaned, "unresolved_placeholder", placeholder.group(0))

    allowed = _confirmed_numbers(lead_state)
    for value in authorized_values:
        if isinstance(value, bool):
            continue
        try:
            allowed.add(Decimal(str(value)).normalize())
        except (InvalidOperation, ValueError):
            continue

    for match in _NUMBER.finditer(_without_ids(cleaned)):
        value = _decimal_expression(match.group(0))
        if value is None or value not in allowed:
            return GuardResult(False, cleaned, "unsupported_number", match.group(0).strip())
    return GuardResult(True, cleaned)


def increment_guard_rejection(state: LeadState) -> LeadState:
    failures = state.failures.model_copy(
        update={"guard_rejections": state.failures.guard_rejections + 1}
    )
    return state.model_copy(update={"failures": failures})


def generate_guarded(
    generate: Callable[[bool], str],
    lead_state: LeadState,
    *,
    resolve: Callable[[str], tuple[str, list[int | float | Decimal], bool]] | None = None,
    where: str = "reply",
    reasons: list[str] | None = None,
) -> tuple[str, LeadState, bool]:
    """Generate, resolve and validate once; retry once with a no-numbers instruction.

    The resolver returns (substituted_text, sourced_values, all_resolved). A rejected
    attempt increments ``guard_rejections``. The returned boolean signals fallback.
    """
    current_state = lead_state
    for retry in (False, True):
        candidate = generate(retry)
        values: list[int | float | Decimal] = []
        resolved = True
        if resolve is not None:
            candidate, values, resolved = resolve(candidate)
        verdict = validate_response(
            candidate,
            authorized_values=values,
            lead_state=current_state,
        )
        if resolved and verdict.accepted:
            return verdict.text, current_state, False
        if verdict.accepted:  # a placeholder the resolver could not fill
            verdict = GuardResult(False, verdict.text, "unresolved_placeholder")
        log_rejection(verdict, where)
        if reasons is not None:
            reasons.append(verdict.reason or "rejected")
        current_state = increment_guard_rejection(current_state)
    return SAFE_FALLBACK, current_state, True
