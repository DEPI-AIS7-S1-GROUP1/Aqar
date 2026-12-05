import pytest

from app.agent.nodes import ask, router
from app.agent.nodes.score import (
    band_for_score,
    calculate_score,
    score_lead,
    score_node,
)
from app.contracts import (
    AffordabilityEntry,
    Band,
    Intent,
    LeadState,
    Score,
    Slot,
    SlotPatch,
    Slots,
)


class RecordingLeadStore:
    def __init__(self):
        self.events = []
        self.states = []

    def add_event(self, lead_id, delta, reason):
        self.events.append((lead_id, delta, reason))

    def upsert_from_state(self, state):
        self.states.append(state)

    def save_handoff(self, brief):
        raise AssertionError("scoring must not save handoffs")


def _slot(value, confirmed=True):
    return Slot(value=value, confirmed=confirmed)


def _lead_state(*, slots=None, score=None, affordability=None):
    return LeadState(
        conversation_id="conversation-test",
        lead_id="lead-test",
        slots=slots or Slots(),
        score=score or Score(),
        affordability=affordability or [],
    )


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (39, Band.COLD),
        (40, Band.WARM),
        (69, Band.WARM),
        (70, Band.HOT),
    ],
)
def test_classification_boundaries(value, expected):
    assert band_for_score(value) == expected


def test_unconfirmed_financial_values_are_not_scored():
    state = _lead_state(
        slots=Slots(
            down_payment_available_egp=_slot(2_000_000, confirmed=False),
            monthly_capacity_egp=_slot(30_000, confirmed=False),
        )
    )

    result = calculate_score(state)

    assert result.value == 0
    assert result.reasons == []


def test_confirmed_factors_sum_with_explanations():
    state = _lead_state(
        slots=Slots(
            timeline=_slot("0-3m"),
            down_payment_available_egp=_slot(1_500_000),
            monthly_capacity_egp=_slot(30_000),
            areas=_slot(["new_cairo"]),
        ),
        affordability=[AffordabilityEntry(listing_id="listing-test", plan_id="plan-test", status="fit")],
    )

    result = calculate_score(state, Intent.VISIT_OR_RESERVE)

    assert result.value == 100
    assert result.band == Band.HOT
    assert any("timeline 0-3m: +30" in reason for reason in result.reasons)
    assert any("affordability fit: +25" in reason for reason in result.reasons)
    assert any("visit or reserve request: +20" in reason for reason in result.reasons)


def test_not_fit_prevents_hot_classification():
    state = _lead_state(
        slots=Slots(
            timeline=_slot("0-3m"),
            down_payment_available_egp=_slot(1_500_000),
            monthly_capacity_egp=_slot(30_000),
            areas=_slot(["new_cairo"]),
        ),
        affordability=[
            AffordabilityEntry(listing_id="listing-test", plan_id="plan-test", status="not_fit")
        ],
    )

    result = calculate_score(state, Intent.VISIT_OR_RESERVE)

    assert result.value == 55
    assert result.band != Band.HOT
    assert "affordability not_fit: -20" in result.reasons


def test_twelve_month_timeline_caps_score_to_warm():
    state = _lead_state(
        slots=Slots(
            timeline=_slot("12m+"),
            down_payment_available_egp=_slot(1_500_000),
            monthly_capacity_egp=_slot(30_000),
            areas=_slot(["new_cairo"]),
        ),
        affordability=[AffordabilityEntry(listing_id="listing-test", plan_id="plan-test", status="fit")],
    )

    result = calculate_score(state, Intent.VISIT_OR_RESERVE)

    assert result.value == 69
    assert result.band == Band.WARM
    assert any("capped at 69" in reason for reason in result.reasons)


def test_score_change_records_reason_and_upserts_state_once():
    store = RecordingLeadStore()
    state = _lead_state(slots=Slots(areas=_slot(["new_cairo"])))

    updated = score_lead(state, lead_store=store)
    unchanged = score_lead(updated, lead_store=store)

    assert updated.score.value == 5
    assert len(store.events) == 1
    assert store.events[0][1] == 5
    assert "confirmed area: +5" in store.events[0][2]
    assert store.states == [updated]
    assert unchanged is updated


def test_score_node_reads_intent_from_extraction_patch():
    store = RecordingLeadStore()
    state = _lead_state()

    result = score_node(
        {"lead_state": state, "slot_patch": type("Patch", (), {"intent": Intent.VISIT_OR_RESERVE})()},
        lead_store=store,
    )

    assert result["score"].value == 20
    assert result["lead_state"].score.band == Band.COLD
    assert "visit or reserve request: +20" in result["score"].reasons


def test_human_request_hands_off_even_when_match_is_possible():
    state = _lead_state(
        slots=Slots(
            areas=_slot(["new_cairo"]),
            down_payment_available_egp=_slot(1_000_000),
            monthly_capacity_egp=_slot(20_000),
        )
    )
    assert router.route_conversation(state, Intent.HUMAN_REQUEST) == router.HANDOFF


def test_hot_visit_or_reserve_hands_off():
    state = _lead_state(score=Score(value=70, band=Band.HOT))
    assert router.route_conversation(state, Intent.VISIT_OR_RESERVE) == router.HANDOFF


def test_visit_or_reserve_hands_off_after_two_asks_even_when_not_hot():
    state = _lead_state()
    assert router.route_conversation(
        {"lead_state": state, "intent": Intent.VISIT_OR_RESERVE, "asking_attempts": 2}
    ) == router.HANDOFF


def test_stale_hot_band_does_not_override_not_fit_handoff_guard():
    state = _lead_state(
        score=Score(value=70, band=Band.HOT),
        affordability=[
            AffordabilityEntry(listing_id="listing-test", plan_id="plan-test", status="not_fit")
        ],
    )
    assert router.route_conversation(state, Intent.VISIT_OR_RESERVE) == router.ASK


def test_sensitive_topic_hands_off_before_match():
    state = _lead_state(
        slots=Slots(
            areas=_slot(["new_cairo"]),
            down_payment_available_egp=_slot(1_000_000),
            monthly_capacity_egp=_slot(20_000),
        )
    )
    assert router.route_conversation(
        state, Intent.SEARCH, sensitive_topic=True
    ) == router.HANDOFF


def test_ai_failure_hands_off_before_answer():
    state = _lead_state()
    assert router.route_conversation(state, Intent.INFO, ai_failure=True) == router.HANDOFF


def test_visit_hands_off_after_two_completed_asking_attempts():
    state = _lead_state()
    assert router.route_conversation(
        {"lead_state": state, "intent": "visit", "asking_attempts": 2}
    ) == router.HANDOFF


def test_visit_does_not_handoff_before_two_asking_attempts():
    state = _lead_state()
    assert router.route_conversation(
        {"lead_state": state, "intent": "visit", "asking_attempts": 1}
    ) == router.ASK


def _complete_slots_state():
    return _lead_state(
        slots=Slots(
            areas=_slot(["new_cairo"]),
            down_payment_available_egp=_slot(1_000_000),
            monthly_capacity_egp=_slot(20_000),
        )
    )


def test_question_after_slots_are_complete_goes_to_answer():
    # e.g. "سوديك كويسة؟" after area, down payment and monthly are confirmed.
    assert router.route_conversation(_complete_slots_state(), Intent.INFO) == router.ANSWER
    assert router.route_conversation(_complete_slots_state(), Intent.OBJECTION) == router.ANSWER


def test_complete_slots_still_match_for_search_and_slot_values():
    state = _complete_slots_state()
    assert router.route_conversation(state, Intent.SEARCH) == router.MATCH
    graph_state = {"lead_state": state,
                   "slot_patch": SlotPatch(intent=Intent.INFO, monthly_capacity_egp=25_000)}
    assert router.route_conversation(graph_state) == router.MATCH


@pytest.mark.parametrize("intent", [Intent.INFO, Intent.OBJECTION])
def test_information_and_objection_route_to_answer(intent):
    assert router.route_conversation(_lead_state(), intent) == router.ANSWER


def test_all_other_incomplete_turns_route_to_ask():
    assert router.route_conversation(_lead_state(), Intent.SEARCH) == router.ASK


@pytest.mark.parametrize(
    ("slots", "expected"),
    [
        (Slots(), "area"),
        (Slots(areas=_slot(["new_cairo"])), "down_payment"),
        (
            Slots(areas=_slot(["new_cairo"]), down_payment_available_egp=_slot(1_000_000)),
            "monthly",
        ),
        (
            Slots(
                areas=_slot(["new_cairo"]),
                down_payment_available_egp=_slot(1_000_000),
                monthly_capacity_egp=_slot(20_000),
            ),
            "timeline",
        ),
        (
            Slots(
                areas=_slot(["new_cairo"]),
                down_payment_available_egp=_slot(1_000_000),
                monthly_capacity_egp=_slot(20_000),
                timeline=_slot("3-12m"),
            ),
            "purpose",
        ),
    ],
)
def test_ask_selects_first_missing_slot_in_required_order(slots, expected):
    assert ask.select_missing_slot(slots) == expected


def test_unconfirmed_area_counts_as_missing():
    slots = Slots(areas=_slot(["new_cairo"], confirmed=False))
    assert ask.select_missing_slot(slots) == "area"


def test_ask_node_returns_one_question_for_one_selected_slot(monkeypatch):
    prompts = []

    def fake_chat(messages):
        prompts.extend(messages)
        return {"content": "إيه القسط الشهري المناسب ليك؟", "tool_calls": []}

    monkeypatch.setattr(ask, "chat", fake_chat)
    slots = Slots(
        areas=_slot(["new_cairo"]),
        down_payment_available_egp=_slot(1_000_000),
    )

    result = ask.ask_node({"slots": slots, "asking_attempts": 1})

    assert result["ask_slot"] == "monthly"
    assert result["question"] == result["reply_text"]
    assert result["question"].count("؟") + result["question"].count("?") == 1
    assert result["asking_attempts"] == 2
    assert "القسط الشهري المناسب" in prompts[1]["content"]


def test_ask_node_accepts_normalized_arabic_area_question(monkeypatch):
    monkeypatch.setattr(
        ask, "chat", lambda _messages: {"content": "تحب تكون في أنهي منطقة؟"}
    )

    result = ask.ask_node({"slots": Slots()})

    assert result["ask_slot"] == "area"
    assert result["question"] == "تحب تكون في أنهي منطقة؟"


def test_ask_node_falls_back_to_one_safe_question(monkeypatch):
    monkeypatch.setattr(
        ask, "chat", lambda _messages: {"content": "تحب مقدم 50 ألف ولا القسط كام؟"}
    )
    result = ask.ask_node({"slots": Slots()})

    assert result["ask_slot"] == "area"
    assert result["question"] == ask._FALLBACKS["area"]
    assert result["question"].count("؟") == 1


def test_ask_node_does_not_call_llm_when_every_required_slot_is_confirmed(monkeypatch):
    def fail_chat(_messages):
        raise AssertionError("LLM should not be called when there is no missing slot")

    monkeypatch.setattr(ask, "chat", fail_chat)
    slots = Slots(
        areas=_slot(["new_cairo"]),
        down_payment_available_egp=_slot(1_000_000),
        monthly_capacity_egp=_slot(20_000),
        timeline=_slot("3-12m"),
        purpose=_slot("live"),
    )

    result = ask.ask_node({"slots": slots})

    assert result["ask_slot"] is None
    assert result["question"] is None
