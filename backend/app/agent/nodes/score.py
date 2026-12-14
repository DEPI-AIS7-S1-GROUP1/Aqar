"""Deterministic lead scoring from customer-confirmed slots and outcomes."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from app.agent.deps import get_deps
from app.contracts import Band, Intent, LeadState, Score
from app.services.interfaces import LeadStore

# Kept in sync with config/scoring.yaml. The runtime does not require a YAML parser.
_TIMELINE_POINTS = {"0-3m": 30, "3-12m": 15, "12m+": 0}
_AFFORDABILITY_POINTS = {"fit": 25, "tight": 10, "not_fit": -20, "unknown": 0}
_DOWN_PAYMENT_POINTS = 10
_MONTHLY_POINTS = 10
# A confirmed total (cash) budget is worth the same as down payment + installment:
# the money side counts once, whichever path the customer took.
_BUDGET_POINTS = _DOWN_PAYMENT_POINTS + _MONTHLY_POINTS
_AREA_POINTS = 5
_VISIT_POINTS = 20
# Asking for a person is a strong buying signal. Kept after the handoff (the trigger is
# saved on the lead) so a later turn after a broker release does not drop it.
_HUMAN_REQUEST_POINTS = 15


def band_for_score(value: int) -> Band:
    """Classify a numeric score using the contract boundaries."""
    if value >= 70:
        return Band.HOT
    if value >= 40:
        return Band.WARM
    return Band.COLD


def _intent_value(intent: Intent | str | None) -> str | None:
    if isinstance(intent, Intent):
        return intent.value
    return intent


def _affordability_status(state: LeadState) -> str | None:
    statuses = {entry.status for entry in state.affordability}
    # A not-fit plan is the conservative lead-level outcome and blocks Hot routing.
    if "not_fit" in statuses:
        return "not_fit"
    if "fit" in statuses:
        return "fit"
    if "tight" in statuses:
        return "tight"
    if "unknown" in statuses:
        return "unknown"
    return None


def calculate_score(
    state: LeadState, intent: Intent | str | None = None
) -> Score:
    """Calculate score, band and factor explanations without side effects."""
    points = 0
    reasons: list[str] = []

    timeline = state.slots.timeline
    if timeline.confirmed and timeline.value is not None:
        contribution = _TIMELINE_POINTS.get(timeline.value, 0)
        points += contribution
        reasons.append(f"timeline {timeline.value}: {contribution:+d}")

    down_payment = state.slots.down_payment_available_egp
    monthly = state.slots.monthly_capacity_egp
    budget = state.slots.budget_total_egp
    installment_points = 0
    installment_reasons: list[str] = []
    if down_payment.confirmed and down_payment.value is not None:
        installment_points += _DOWN_PAYMENT_POINTS
        installment_reasons.append(f"confirmed down payment: +{_DOWN_PAYMENT_POINTS}")
    if monthly.confirmed and monthly.value is not None:
        installment_points += _MONTHLY_POINTS
        installment_reasons.append(f"confirmed monthly capacity: +{_MONTHLY_POINTS}")
    if budget.confirmed and budget.value is not None and installment_points < _BUDGET_POINTS:
        points += _BUDGET_POINTS
        reasons.append(f"confirmed total budget: +{_BUDGET_POINTS}")
    else:
        points += installment_points
        reasons.extend(installment_reasons)

    area = state.slots.areas
    if area.confirmed and area.value:
        points += _AREA_POINTS
        reasons.append(f"confirmed area: +{_AREA_POINTS}")

    affordability = _affordability_status(state)
    if affordability is not None:
        contribution = _AFFORDABILITY_POINTS[affordability]
        points += contribution
        reasons.append(f"affordability {affordability}: {contribution:+d}")

    if _intent_value(intent) == Intent.VISIT_OR_RESERVE.value:
        points += _VISIT_POINTS
        reasons.append(f"visit or reserve request: +{_VISIT_POINTS}")

    if (_intent_value(intent) == Intent.HUMAN_REQUEST.value
            or state.handoff.trigger == Intent.HUMAN_REQUEST.value):
        points += _HUMAN_REQUEST_POINTS
        reasons.append(f"human request: +{_HUMAN_REQUEST_POINTS}")

    # 12m+ contributes no timeline points and must never be Hot. The maximum
    # possible raw sum with that timeline is 70, so cap the stored score at 69.
    if timeline.confirmed and timeline.value == "12m+" and points >= 70:
        points = 69
        reasons.append("12m+ timeline: score capped at 69 to prevent Hot classification")

    return Score(value=points, band=band_for_score(points), reasons=reasons)


def score_lead(
    state: LeadState,
    lead_store: LeadStore | None = None,
    intent: Intent | str | None = None,
) -> LeadState:
    """Update a lead score and record exactly one event when the score changes."""
    updated_score = calculate_score(state, intent)
    if updated_score == state.score:
        return state

    old_value = state.score.value
    delta = updated_score.value - old_value
    updated_state = state.model_copy(update={"score": updated_score})
    store = lead_store if lead_store is not None else get_deps().lead_store
    explanation = "; ".join(updated_score.reasons) or "no confirmed scoring factors"
    # RealLeadStore requires the lead row before inserting its score event.
    store.upsert_from_state(updated_state)
    store.add_event(
        updated_state.lead_id,
        delta,
        f"Score changed from {old_value} to {updated_score.value}: {explanation}",
    )
    return updated_state


def score_node(
    graph_state: Mapping[str, Any], lead_store: LeadStore | None = None
) -> dict[str, Any]:
    """LangGraph node adapter; intent is supplied by the extraction patch."""
    state = graph_state.get("lead_state")
    if not isinstance(state, LeadState):
        return dict(graph_state)
    patch = graph_state.get("slot_patch")
    intent = graph_state.get("intent") or getattr(patch, "intent", None)
    updated_state = score_lead(state, lead_store=lead_store, intent=intent)
    result = dict(graph_state)
    result["lead_state"] = updated_state
    result["score"] = updated_state.score
    return result
