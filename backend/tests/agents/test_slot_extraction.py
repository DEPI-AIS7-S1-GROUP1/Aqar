"""Tests for structured slot extraction and financial validation."""

import json
from pathlib import Path

import pytest

from app.agent.nodes import extract
from app.agent.nodes.validate import apply_patch_to_slots, validate_node, validate_patch
from app.contracts import Failures, Intent, LeadState, SlotPatch, Slots

DATASET = Path(__file__).parent / "data" / "slot_extraction_messages.json"
CASES = json.loads(DATASET.read_text(encoding="utf-8"))


def test_ten_message_dataset_extracts_expected_slots(monkeypatch):
    correct = 0
    for case in CASES:
        def fake_chat(_messages, tools=None, response_format=None, *, _case=case):
            assert tools[0]["function"]["name"] == extract.TOOL_NAME
            return {
                "content": None,
                "tool_calls": [
                    {"name": extract.TOOL_NAME, "arguments": _case["model_fields"]}
                ],
            }

        monkeypatch.setattr(extract, "chat", fake_chat)
        patch = extract.extract_slot_patch(case["message"])
        actual = patch.model_dump(mode="json")
        if actual == case["expected"]:
            correct += 1
        assert actual == case["expected"]

    assert correct >= 8


@pytest.mark.parametrize(
    ("message", "expected"),
    [
        ("معايا مليون ونص مقدم", 1_500_000),
        ("مقدم نص مليون", 500_000),
        ("مقدم 30 ألف", 30_000),
        ("monthly 30k", 30_000),
        ("mogdam 750 alf", 750_000),
        ("المقدم ١٬٥٠٠٬٠٠٠", 1_500_000),
    ],
)
def test_python_number_parser_supports_egyptian_and_mixed_forms(message, expected):
    values = extract.extract_financial_values(message)
    assert expected in values.values()


def test_llm_numeric_values_are_overridden_by_python_parser(monkeypatch):
    monkeypatch.setattr(
        extract,
        "chat",
        lambda *_args, **_kwargs: {
            "tool_calls": [
                {
                    "name": extract.TOOL_NAME,
                    "arguments": {
                        "intent": "search",
                        "down_payment_available_egp": 999_999,
                        "monthly_capacity_egp": 999_999,
                    },
                }
            ]
        },
    )

    patch = extract.extract_slot_patch("محتاج شقة في التجمع")

    assert patch.down_payment_available_egp is None
    assert patch.monthly_capacity_egp is None


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("down_payment_available_egp", 50_000),
        ("down_payment_available_egp", 100_000_000),
        ("monthly_capacity_egp", 1_000),
        ("monthly_capacity_egp", 2_000_000),
        # Low amounts are accepted (feedback round 1): the agent says honestly what
        # the listed units need instead of dropping the value and asking again.
        ("down_payment_available_egp", 5_000),
        ("monthly_capacity_egp", 500),
    ],
)
def test_financial_validation_accepts_range_boundaries(field, value):
    assert getattr(validate_patch(SlotPatch(**{field: value})), field) == value


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("down_payment_available_egp", 0),
        ("down_payment_available_egp", -5_000),
        ("down_payment_available_egp", 100_000_001),
        ("monthly_capacity_egp", 0),
        ("monthly_capacity_egp", 2_000_001),
        ("monthly_capacity_egp", float("inf")),
        ("budget_total_egp", float("nan")),
    ],
)
def test_financial_validation_clears_invalid_values(field, value):
    patch = validate_patch(SlotPatch(**{field: value}))
    assert getattr(patch, field) is None


def test_new_values_are_unconfirmed_and_missing_values_stay_none():
    slots = Slots()
    patch = validate_patch(
        SlotPatch(
            down_payment_available_egp=1_500_000,
            monthly_capacity_egp=30_000,
            intent=Intent.SEARCH,
        )
    )

    updated = apply_patch_to_slots(slots, patch)

    assert updated.down_payment_available_egp.value == 1_500_000
    assert updated.down_payment_available_egp.confirmed is False
    assert updated.monthly_capacity_egp.value == 30_000
    assert updated.monthly_capacity_egp.confirmed is False
    assert updated.budget_total_egp.value is None
    assert updated.budget_total_egp.confirmed is False


def test_validate_node_preserves_state_and_clears_out_of_range_slots():
    lead_state = LeadState(conversation_id="conversation-test", lead_id="lead-test")
    original = {
        "user_text": "مقدم 200 مليون",
        "lead_state": lead_state,
        "reply_text": "keep this",
        "slot_patch": SlotPatch(down_payment_available_egp=200_000_000),
    }

    result = validate_node(original)

    assert result["reply_text"] == "keep this"
    assert result["slot_patch"].down_payment_available_egp is None
    assert result["lead_state"].slots.down_payment_available_egp.value is None
    assert lead_state.slots.down_payment_available_egp.value is None


def test_extraction_retries_once_includes_parse_error_and_preserves_state(monkeypatch):
    calls: list[list[dict[str, str]]] = []

    def broken_chat(messages, **_kwargs):
        calls.append(messages)
        return {"content": "not valid json", "tool_calls": []}

    monkeypatch.setattr(extract, "chat", broken_chat)
    lead_state = LeadState(conversation_id="conversation-test", lead_id="lead-test")
    state = {
        "user_text": "بدور على شقة",
        "lead_state": lead_state,
        "reply_text": "unchanged",
    }

    result = extract.extract_node(state)

    assert len(calls) == 2
    assert any("JSONDecodeError" in message["content"] for message in calls[1])
    assert result["slot_patch"] == SlotPatch()
    assert result["reply_text"] == "unchanged"
    assert result["lead_state"].failures.extraction_retries == 1
    assert result["lead_state"].slots == lead_state.slots
    assert lead_state.failures.extraction_retries == 0


def test_extraction_recovers_on_single_retry_without_incrementing_failures(monkeypatch):
    count = 0

    def recover(messages, **_kwargs):
        nonlocal count
        count += 1
        if count == 1:
            return {"content": "not json", "tool_calls": []}
        return {
            "tool_calls": [
                {"name": extract.TOOL_NAME, "arguments": {"intent": "info"}}
            ]
        }

    monkeypatch.setattr(extract, "chat", recover)
    lead_state = LeadState(conversation_id="conversation-test", lead_id="lead-test")

    result = extract.extract_node({"user_text": "معلومات عن الوحدات", "lead_state": lead_state})

    assert count == 2
    assert result["slot_patch"].intent == Intent.INFO
    assert result["lead_state"].failures.extraction_retries == 0


def test_missing_customer_values_are_none_without_llm_numbers(monkeypatch):
    monkeypatch.setattr(
        extract,
        "chat",
        lambda *_args, **_kwargs: {
            "tool_calls": [{"name": extract.TOOL_NAME, "arguments": {"intent": "info"}}]
        },
    )

    patch = extract.extract_slot_patch("ممكن أعرف تفاصيل الوحدات؟")

    assert patch.down_payment_available_egp is None
    assert patch.monthly_capacity_egp is None
    assert patch.budget_total_egp is None


def test_failures_model_is_not_required_when_lead_state_is_present():
    state = LeadState(conversation_id="conversation-test", lead_id="lead-test")
    assert state.failures == Failures()
