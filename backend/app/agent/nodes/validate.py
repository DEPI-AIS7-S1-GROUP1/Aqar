"""Validation and safe application of newly extracted slot values."""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.agent import phrases
from app.agent.normalize import load_synonyms, normalize_text
from app.contracts import LeadState, Slot, SlotPatch, Slots

# No lower limit beyond "more than zero": a low amount ("٥٠٠٠ جنيه") is accepted and
# the agent says honestly what the listed units need (ask node), instead of dropping
# the value and asking the same question again. Upper limits catch parsing slips.


class _DownPaymentValue(BaseModel):
    model_config = ConfigDict(allow_inf_nan=False)
    value: float = Field(gt=0, le=100_000_000)


class _MonthlyCapacityValue(BaseModel):
    model_config = ConfigDict(allow_inf_nan=False)
    value: float = Field(gt=0, le=2_000_000)


class _BudgetValue(BaseModel):
    model_config = ConfigDict(allow_inf_nan=False)
    value: float = Field(gt=0, le=10_000_000_000)


_CONFIRM_ALL = re.compile(r"(?:كل البيانات|البيانات كلها|كل اللي قلته|اللي قلته كله).*(?:صح|مظبوط|بالظبط|تمام|correct)")
_AFFIRMATION = re.compile(r"(?<!\w)(?:ايوه|اه|نعم|صح|مظبوط|بالظبط|تمام|correct|confirmed)(?!\w)")
_NEGATION = re.compile(r"(?:مش|غلط|غير صحيح|لا\s+|not correct)")
_CONFIRM_MARKERS = {
    "areas": re.compile(r"(?:منطقه|المكان|area)"),
    "down_payment_available_egp": re.compile(r"(?:مقدم|دفعه اولى|down payment)"),
    "monthly_capacity_egp": re.compile(r"(?:قسط|شهري|monthly|installment)"),
    "timeline": re.compile(r"(?:ميعاد|توقيت|ناوي|timeline|وقت الشراء)"),
    "purpose": re.compile(r"(?:سكن|استثمار|الغرض|purpose)"),
    "budget_total_egp": re.compile(r"(?:ميزانيه|اجمالي|budget|السعر الكلي)"),
    "unit_type": re.compile(r"(?:شقه|فيلا|تاون|نوع الوحده|unit type)"),
    "bedrooms_min": re.compile(r"(?:غرف|bedroom)"),
}


# Python-parsed amounts: extract.py reads them from the customer's own text only.
_MONEY_FIELDS = ("down_payment_available_egp", "monthly_capacity_egp", "budget_total_egp")

# Words that show the customer said the LLM-extracted value themselves.
_STATED_MARKERS = {
    "timeline": re.compile(
        r"شهور|اشهر|شهرين|سنه|سنتين|امتي|امتى|دلوقتي|حالا|قريب|فورا|السنه الجايه|month|year|now|asap|soon"
    ),
    "purpose": re.compile(r"سكن|اسكن|اعيش|استثمار|استثمر|ايجار|اجر|live|invest|rent"),
    "unit_type": re.compile(
        r"شقه|فيلا|تاون|توين|دوبلكس|بنتهاوس|ستوديو|شاليه"
        r"|apartment|villa|town|twin|duplex|penthouse|studio|chalet"
    ),
    "bedrooms_min": re.compile(r"غرف|اوض|bedroom|room"),
}

# ask.py slot names -> Slots field names.
ASKED_SLOT_FIELDS = {
    "area": "areas",
    "down_payment": "down_payment_available_egp",
    "monthly": "monthly_capacity_egp",
    "timeline": "timeline",
    "purpose": "purpose",
    "budget_kind": "budget_total_egp",
}
_BUDGET_WORDS = re.compile(r"ميزانيه|budget|اجمالي|بسعر|السعر الكلي")


def _match_text(text: str) -> str:
    return (normalize_text(text) or "").casefold()


def _area_keys_by_id() -> dict[str, list[str]]:
    keys: dict[str, list[str]] = {}
    for key, area_id in load_synonyms().items():
        keys.setdefault(area_id, []).append(key)
    return keys


_AREA_KEYS = _area_keys_by_id()


def _area_named(area_id: str, text: str) -> bool:
    return any(key in text for key in _AREA_KEYS.get(area_id, ()))


def stated_fields(text: str, patch: SlotPatch, asked_field: str | None = None) -> set[str]:
    """Patch fields whose value the customer said in this message.

    * areas: every extracted area is named in the text.
    * money: always, since extract.py parses it from the text in Python.
    * other fields: a marker word is in the text, or the message answers the
      question the bot just asked about that field.
    LLM values with no such evidence are guesses and stay unconfirmed.
    """
    normalized = _match_text(text)
    stated: set[str] = set()
    if patch.areas and all(_area_named(area, normalized) for area in patch.areas):
        stated.add("areas")
    stated.update(name for name in _MONEY_FIELDS if getattr(patch, name) is not None)
    # "معايا ١٠ مليون" may be the whole budget or the down payment: keep it
    # unconfirmed and ask once (ask node, slot "budget_kind"). "في حدود ٥ مليون"
    # or "ميزانيتي ..." is clearly a total budget.
    if (
        patch.budget_total_egp is not None
        and asked_field != "budget_total_egp"
        and not phrases.total_budget_is_clear(text)
    ):
        stated.discard("budget_total_egp")
    for name, marker in _STATED_MARKERS.items():
        if getattr(patch, name) is not None and (marker.search(normalized) or asked_field == name):
            stated.add(name)
    return stated


def assign_bare_amount(patch: SlotPatch, text: str, asked_field: str | None) -> SlotPatch:
    """A bare amount ("2 مليون") answering a money question belongs to that question.

    extract.py files an amount with a unit but no marker word as the total budget.
    """
    if (
        asked_field in ("down_payment_available_egp", "monthly_capacity_egp")
        and getattr(patch, asked_field) is None
        and patch.budget_total_egp is not None
        and not _BUDGET_WORDS.search(_match_text(text))
    ):
        return patch.model_copy(update={asked_field: patch.budget_total_egp, "budget_total_egp": None})
    return patch


def _affirms_asked_slot(text: str, slots: Slots, asked_field: str | None) -> set[str]:
    """A bare "ايوه / تمام / صح" confirms the slot the bot just asked about."""
    if asked_field is None or getattr(slots, asked_field).value is None:
        return set()
    normalized = normalize_text(text) or ""
    if _NEGATION.search(normalized) or not _AFFIRMATION.search(normalized):
        return set()
    return {asked_field}


def _explicitly_confirmed_fields(text: str, slots: Slots, patch: SlotPatch) -> set[str]:
    """Return only previously stated fields explicitly affirmed by this message."""
    normalized = normalize_text(text) or ""
    if _NEGATION.search(normalized) or not _AFFIRMATION.search(normalized):
        return set()
    if _CONFIRM_ALL.search(normalized):
        return {
            name for name in Slots.model_fields
            if getattr(slots, name).value is not None or getattr(patch, name) is not None
        }
    return {
        name for name, marker in _CONFIRM_MARKERS.items()
        if marker.search(normalized)
        and (getattr(slots, name).value is not None or getattr(patch, name) is not None)
    }


def _confirm_fields(slots: Slots, field_names: set[str]) -> Slots:
    updated = slots.model_copy(deep=True)
    for name in field_names:
        slot = getattr(updated, name)
        if slot.value is not None:
            setattr(updated, name, slot.model_copy(update={"confirmed": True}))
    return updated


def _validated_value(value: float | None, model: type[BaseModel]) -> float | None:
    if value is None:
        return None
    try:
        return float(model.model_validate({"value": value}).value)
    except ValidationError:
        return None


def validate_patch(patch: SlotPatch) -> SlotPatch:
    """Clear invalid financial values while preserving every other extracted field."""
    return patch.model_copy(
        update={
            "down_payment_available_egp": _validated_value(
                patch.down_payment_available_egp, _DownPaymentValue
            ),
            "monthly_capacity_egp": _validated_value(
                patch.monthly_capacity_egp, _MonthlyCapacityValue
            ),
            "budget_total_egp": _validated_value(patch.budget_total_egp, _BudgetValue),
        }
    )


def apply_patch_to_slots(
    slots: Slots, patch: SlotPatch, stated: set[str] | frozenset[str] = frozenset()
) -> Slots:
    """Apply present values. Fields in ``stated`` (the customer said them) are confirmed
    and replace any earlier value, so corrections work. Other values are guesses: they
    stay unconfirmed and never overwrite a value the customer already confirmed."""
    updated = slots.model_copy(deep=True)
    for name, value in patch.model_dump(exclude_none=True).items():
        if name == "intent" or not hasattr(updated, name):
            continue
        current_slot = getattr(updated, name)
        if name in stated:
            setattr(updated, name, current_slot.model_copy(update={"value": value, "confirmed": True}))
        elif not (current_slot.confirmed and current_slot.value is not None):
            setattr(updated, name, current_slot.model_copy(update={"value": value, "confirmed": False}))
    return updated


def resolve_budget_kind(text: str, slots: Slots, patch: SlotPatch) -> Slots:
    """Apply the answer to "الـ١٠ مليون دول ميزانيتك كلها كاش، ولا ده المقدم؟".

    "ده المقدم" moves the amount to the down payment; anything else ("كاش",
    "ميزانيتي كلها", or an unclear reply) keeps it as the total budget, confirmed,
    so the question is asked once and never loops.
    """
    budget = slots.budget_total_egp
    if budget.value is None:
        return slots
    updated = slots.model_copy(deep=True)
    if phrases.budget_kind_answer(text) == "down":
        down = patch.down_payment_available_egp
        updated.down_payment_available_egp = Slot(
            value=down if down is not None else budget.value, confirmed=True
        )
        updated.budget_total_egp = Slot()
    else:
        updated.budget_total_egp = budget.model_copy(update={"confirmed": True})
    return updated


def validate_node(state: Mapping[str, Any]) -> dict[str, Any]:
    """LangGraph node: validate the patch and safely update LeadState slots."""
    updated = dict(state)
    text = str(state.get("user_text", ""))
    asked_field = ASKED_SLOT_FIELDS.get(str(state.get("asked_slot")))
    raw_patch = state.get("slot_patch")
    patch = raw_patch if isinstance(raw_patch, SlotPatch) else SlotPatch()
    patch = validate_patch(assign_bare_amount(patch, text, asked_field))
    updated["slot_patch"] = patch
    lead_state = state.get("lead_state")
    if isinstance(lead_state, LeadState):
        confirmed_fields = _explicitly_confirmed_fields(text, lead_state.slots, patch)
        slots = apply_patch_to_slots(
            lead_state.slots, patch, stated_fields(text, patch, asked_field)
        )
        confirmed_fields |= _affirms_asked_slot(text, slots, asked_field)
        slots = _confirm_fields(slots, confirmed_fields)
        if state.get("asked_slot") == "budget_kind":
            slots = resolve_budget_kind(text, slots, patch)
        updated["lead_state"] = lead_state.model_copy(update={"slots": slots})
        # Which slots this message changed (value or confirmation). The router uses it
        # to tell a question about a place ("الشيخ زايد كويسة؟") from a new area.
        updated["changed_slots"] = [
            name for name in Slots.model_fields
            if getattr(lead_state.slots, name) != getattr(slots, name)
        ]
    else:
        updated["changed_slots"] = []
    return updated
