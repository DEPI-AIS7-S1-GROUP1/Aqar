"""Placeholder-only response generation with trusted data resolution."""

from __future__ import annotations

import logging
import re
from collections.abc import Mapping
from decimal import Decimal, InvalidOperation
from typing import Any

from app.agent import llm
from app.agent.deps import get_deps
from app.agent.nodes.guard import (
    HANDOFF_AFTER_FALLBACKS,
    NEUTRAL_FALLBACK,
    SAFE_FALLBACK,
    generate_guarded,
    increment_guard_rejection,
    log_rejection,
    sanitize_pii,
    validate_response,
)
from app.contracts import LeadState

logger = logging.getLogger(__name__)

_PLACEHOLDER = re.compile(r"\{(price|down_payment|monthly|slot):([^{}]+)\}")
_MASK_NUMBERS = re.compile(r"(?<!\w)(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?(?:\s*(?:million|millions|m|thousand|k))?", re.IGNORECASE)
_SLOT_PLACEHOLDERS = {
    "down_payment": "down_payment_available_egp",
    "monthly": "monthly_capacity_egp",
    "price": "budget_total_egp",
}


def _format_number(value: float | Decimal) -> str:
    number = Decimal(str(value))
    if number == number.to_integral_value():
        return f"{int(number):,}"
    return f"{number:,.2f}".rstrip("0").rstrip(".")


def _available_listing_ids(state: Mapping[str, Any], lead_state: LeadState) -> list[str]:
    ids = [*state.get("card_listing_ids", []), *lead_state.shown_listing_ids]
    ids.extend(entry.listing_id for entry in lead_state.affordability)
    return list(dict.fromkeys(item for item in ids if isinstance(item, str)))


def _trusted_plan(listing_id: str | None, plan_id: str, state: Mapping[str, Any], lead_state: LeadState, deps: Any):
    listing_ids = [listing_id] if listing_id else _available_listing_ids(state, lead_state)
    if listing_id and ":" in plan_id:
        _, plan_id = plan_id.split(":", 1)
    for candidate_id in listing_ids:
        listing = deps.repo.get(candidate_id)
        if listing is None:
            continue
        for payment_plan in deps.repo.plans_for(candidate_id):
            if payment_plan.plan_id == plan_id:
                return listing, payment_plan
    return None, None


def resolve_placeholders(
    text: str, state: Mapping[str, Any], lead_state: LeadState, deps: Any
) -> tuple[str, list[int | float | Decimal], bool]:
    """Substitute only confirmed slots or values returned by ListingRepo/Finance."""
    values: list[int | float | Decimal] = []
    all_resolved = True

    def replace(match: re.Match[str]) -> str:
        nonlocal all_resolved
        kind, reference = match.group(1), match.group(2).strip()
        value: int | float | Decimal | None = None
        if kind == "slot":
            slot = getattr(lead_state.slots, reference, None)
            if slot is not None and slot.confirmed and isinstance(slot.value, (int, float)):
                value = slot.value
        elif reference.casefold() in {"customer", "confirmed", "customer_slot"}:
            slot_name = _SLOT_PLACEHOLDERS[kind]
            slot = getattr(lead_state.slots, slot_name)
            if slot.confirmed and slot.value is not None:
                value = slot.value
        elif kind == "price":
            listing = deps.repo.get(reference)
            if listing is not None and listing.listing_id == reference:
                value = listing.price_egp
        else:
            listing_id, plan_id = (reference.split(":", 1) if ":" in reference else (None, reference))
            listing, payment_plan = _trusted_plan(listing_id, plan_id, state, lead_state, deps)
            if listing is not None and payment_plan is not None:
                built = deps.finance.build_plan(listing, payment_plan)
                candidate = getattr(built, "down_payment_egp", None) if kind == "down_payment" else getattr(
                    built, "monthly_equivalent_egp", None
                )
                if candidate is None and kind == "monthly" and payment_plan.frequency == "monthly":
                    candidate = getattr(built, "installment_egp", None)
                if isinstance(candidate, (int, float)):
                    value = candidate
        if value is None:
            all_resolved = False
            return match.group(0)
        values.append(value)
        return _format_number(value)

    substituted = _PLACEHOLDER.sub(replace, text)
    # Unknown placeholder families also fail closed instead of passing unresolved text.
    if "{" in substituted or "}" in substituted:
        all_resolved = False
    return substituted, values, all_resolved


def _prompt_context(state: Mapping[str, Any]) -> str:
    raw = str(state.get("response_context", state.get("user_text", state.get("text", ""))))
    safe = sanitize_pii(raw)
    return _MASK_NUMBERS.sub("[معلومة رقمية؛ استخدم placeholder موثوقًا عند الحاجة]", safe)


def _authorized_numbers(state: Mapping[str, Any]) -> list[Decimal]:
    values: list[Decimal] = []
    for item in state.get("authorized_numbers") or []:
        try:
            values.append(Decimal(str(item)))
        except (InvalidOperation, ValueError):
            continue
    return values


def _finish(updated: dict[str, Any], state: Mapping[str, Any]) -> dict[str, Any]:
    """Pick the fallback line and track how many fallbacks came in a row.

    A broker is offered (SAFE_FALLBACK) only after HANDOFF_AFTER_FALLBACKS fallbacks in
    a row; before that the reply is a neutral line. A good reply resets the streak.
    """
    if updated.get("guard_fallback"):
        streak = int(state.get("fallback_streak") or 0) + 1
        updated["reply_text"] = SAFE_FALLBACK if streak >= HANDOFF_AFTER_FALLBACKS else NEUTRAL_FALLBACK
        updated["sources"] = None
    else:
        streak = 0
    updated["fallback_streak"] = streak
    return updated


def _log_answer_turn(updated: Mapping[str, Any]) -> None:
    """One INFO line per answer turn: counts, score and guard result only, no text."""
    stats = updated.get("answer_stats")
    if not isinstance(stats, Mapping):
        return
    top = stats.get("top_score")
    logger.info("answer: hits=%d top_score=%s guard=%s fallback=%s",
                int(stats.get("hits") or 0),
                f"{top:.3f}" if isinstance(top, (int, float)) else "none",
                stats.get("guard") or "pass",
                bool(updated.get("guard_fallback")))


def respond_node(state: Mapping[str, Any], *, deps: Any | None = None) -> dict[str, Any]:
    """Generate a response template, substitute trusted values and run Number Guard."""
    updated = _respond(state, deps)
    if isinstance(state.get("lead_state"), LeadState):
        _finish(updated, state)
    _log_answer_turn(updated)
    return updated


def _respond(state: Mapping[str, Any], deps: Any | None) -> dict[str, Any]:
    updated = dict(state)
    lead_state = state.get("lead_state")
    if not isinstance(lead_state, LeadState):
        return updated
    services = deps if deps is not None else get_deps()
    existing = state.get("reply_text")
    if isinstance(existing, str) and existing.strip():
        substituted, sourced, resolved = resolve_placeholders(existing, state, lead_state, services)
        # Numbers the producing node already sourced (the answer node: numbers written
        # in the retrieved passages) stay authorized in this final check.
        sourced = [*sourced, *_authorized_numbers(state)]
        verdict = validate_response(
            substituted,
            authorized_values=sourced,
            lead_state=lead_state,
        )
        if resolved and verdict.accepted:
            updated["reply_text"] = verdict.text
            return updated
        log_rejection(verdict, f"respond:{state.get('route') or 'node'}")
        if isinstance(updated.get("answer_stats"), Mapping):
            updated["answer_stats"] = {**updated["answer_stats"],
                                       "guard": f"blocked:{verdict.reason or 'rejected'}"}
        # Ask and RAG nodes already have their own one-retry guard. If an invalid
        # response somehow reaches this final boundary, fail closed and never leak it.
        failed_state = increment_guard_rejection(increment_guard_rejection(lead_state))
        updated["reply_text"] = SAFE_FALLBACK
        updated["sources"] = None  # the fallback is not built from any source
        updated["lead_state"] = failed_state
        updated["guard_fallback"] = True
        return updated

    listing_ids = _available_listing_ids(state, lead_state)
    plan_ids = list(dict.fromkeys(entry.plan_id for entry in lead_state.affordability))
    safe_context = _prompt_context(state)
    system = (
        "اكتب ردًا مصريًا قصيرًا كقالب. ممنوع كتابة أي رقم أو مبلغ بنفسك. "
        "استخدم placeholders فقط للأرقام المتاحة: {price:listing_id}, "
        "{down_payment:plan_id}, {monthly:plan_id}, أو {slot:confirmed_numeric_slot}. "
        "لا تخترع معرّفًا؛ لا تستخدم إلا المعرفات المقدمة. إذا لم تحتج رقمًا فلا تستخدم placeholder."
    )

    def generate(retry: bool) -> str:
        user = (
            f"السياق المنقح: {safe_context}\n"
            f"معرفات العقارات المتاحة: {', '.join(listing_ids) or 'لا يوجد'}\n"
            f"معرفات الخطط المسجلة: {', '.join(plan_ids) or 'لا يوجد'}"
        )
        if retry:
            user += "\nإعادة المحاولة: احذف كل الأرقام تمامًا، ولا تستخدم إلا placeholders المذكورة."
        response = llm.chat([
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ])
        content = response.get("content") if isinstance(response, Mapping) else None
        return str(content or "")

    resolver = lambda template: resolve_placeholders(template, state, lead_state, services)
    reply, updated_lead_state, used_fallback = generate_guarded(
        generate, lead_state, resolve=resolver, where="respond")
    updated["reply_text"] = reply
    updated["lead_state"] = updated_lead_state
    updated["guard_fallback"] = used_fallback
    return updated
