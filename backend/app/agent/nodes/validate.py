"""Validation and safe application of newly extracted slot values."""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.agent.normalize import normalize_text
from app.contracts import LeadState, SlotPatch, Slots


class _DownPaymentValue(BaseModel):
    model_config = ConfigDict(allow_inf_nan=False)
    value: float = Field(ge=50_000, le=100_000_000)


class _MonthlyCapacityValue(BaseModel):
    model_config = ConfigDict(allow_inf_nan=False)
    value: float = Field(ge=1_000, le=2_000_000)


class _BudgetValue(BaseModel):
    model_config = ConfigDict(allow_inf_nan=False)
    value: float = Field(ge=0)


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


def apply_patch_to_slots(slots: Slots, patch: SlotPatch) -> Slots:
    """Apply only present values; every newly written slot stays unconfirmed."""
    updated = slots.model_copy(deep=True)
    for name, value in patch.model_dump(exclude_none=True).items():
        if name == "intent" or not hasattr(updated, name):
            continue
        current_slot = getattr(updated, name)
        setattr(
            updated,
            name,
            current_slot.model_copy(update={"value": value, "confirmed": False}),
        )
    return updated


def validate_node(state: Mapping[str, Any]) -> dict[str, Any]:
    """LangGraph node: validate the patch and safely update LeadState slots."""
    updated = dict(state)
    raw_patch = state.get("slot_patch")
    patch = validate_patch(raw_patch if isinstance(raw_patch, SlotPatch) else SlotPatch())
    updated["slot_patch"] = patch
    lead_state = state.get("lead_state")
    if isinstance(lead_state, LeadState):
        confirmed_fields = _explicitly_confirmed_fields(
            str(state.get("user_text", "")), lead_state.slots, patch
        )
        slots = apply_patch_to_slots(lead_state.slots, patch)
        slots = _confirm_fields(slots, confirmed_fields)
        updated["lead_state"] = lead_state.model_copy(update={"slots": slots})
    return updated
