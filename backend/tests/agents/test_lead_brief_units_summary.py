"""Lead detail: every shown unit is listed and a summary is built (manual test bugs).

- "الوحدات اللي اتعرضت" showed (١) when three cards were shown: only units with an
  affordability entry were listed (a unit with no payment plan had none), and after a
  restart the agent's state no longer knew the earlier cards.
- "الملخص" always showed "غير متوفر": summary_text was never filled.
"""

from app.agent.nodes.guard import numbers_in
from app.agent.nodes.handoff import build_lead_brief, build_summary, matched_units_for
from app.contracts import (
    AffordabilityEntry,
    Band,
    ConfirmedSlots,
    LeadBrief,
    LeadState,
    MatchedUnit,
    Score,
    Slot,
    Slots,
)
from app.services.broker_leads import with_shown_units

SLOTS = Slots(
    areas=Slot(value=["sheikh_zayed"], confirmed=True),
    down_payment_available_egp=Slot(value=2_000_000, confirmed=True),
    monthly_capacity_egp=Slot(value=40_000, confirmed=True),
    timeline=Slot(value="0-3m", confirmed=True),
)


def _state(**update):
    base = LeadState(
        conversation_id="c", lead_id="l", slots=SLOTS,
        score=Score(value=60, band=Band.WARM),
        shown_listing_ids=["SZ-1", "SZ-2", "SZ-3", "SZ-4", "SZ-5"],
        affordability=[
            AffordabilityEntry(listing_id="SZ-1", plan_id="p1", status="fit"),
            AffordabilityEntry(listing_id="SZ-1", plan_id="p1b", status="not_fit"),
            AffordabilityEntry(listing_id="SZ-2", plan_id="p2", status="tight"),
            # SZ-3 has no payment plan: no entry. SZ-4 and SZ-5 come from a second match turn.
            AffordabilityEntry(listing_id="SZ-4", plan_id="p4", status="fit"),
        ],
    )
    return base.model_copy(update=update)


def test_every_shown_card_of_every_match_turn_is_listed_once():
    brief = build_lead_brief({"lead_state": _state(),
                              "card_listing_ids": ["SZ-4", "SZ-5", "SZ-1"]})  # repeats
    assert [u.listing_id for u in brief.matched_units] == ["SZ-1", "SZ-2", "SZ-3", "SZ-4", "SZ-5"]
    by_id = {u.listing_id: u for u in brief.matched_units}
    assert by_id["SZ-1"].plan_id == "p1" and by_id["SZ-1"].affordability == "fit"  # best plan
    assert by_id["SZ-3"].plan_id is None and by_id["SZ-3"].affordability == "unknown"


def test_three_cards_without_plans_count_as_three():
    units = matched_units_for(LeadState(conversation_id="c", lead_id="l"), ["A", "B", "C"])
    assert len(units) == 3


def test_summary_is_built_from_confirmed_slots_units_and_trigger():
    brief = build_lead_brief({"lead_state": _state(), "intent": "human_request"})
    text = brief.summary_text
    assert text is not None
    assert "الشيخ زايد" in text
    assert "2,000,000 جنيه" in text and "40,000 جنيه" in text
    assert "خلال ٣ شهور" in text
    assert "عدد الوحدات اللي اتعرضت عليه: 5" in text
    assert "العميل طلب يكلم حد من الفريق" in text
    # Honesty rule: every number is a confirmed value or a count of shown cards.
    allowed = {2_000_000, 40_000, 5, 2, 1, 3}  # amounts, unit count, per-status counts, ٣
    assert {int(n) for n in numbers_in(text)} <= allowed


def test_unconfirmed_values_never_reach_the_summary():
    slots = Slots(down_payment_available_egp=Slot(value=9_000_000, confirmed=False))
    brief = build_lead_brief({"lead_state": LeadState(conversation_id="c", lead_id="l",
                                                      slots=slots)})
    assert brief.summary_text is None or "9,000,000" not in brief.summary_text


def test_nothing_known_gives_no_summary():
    assert build_summary(ConfirmedSlots(), [], "in_progress", ["x"]) is None


def test_a_saved_brief_gets_the_cards_from_the_messages():
    """Briefs saved before the fix (or after a restart) list one unit and no summary."""
    old = LeadBrief(lead_id="l", trigger="human_request", band=Band.COLD, score=20,
                    confirmed=ConfirmedSlots(areas=["new_cairo"]),
                    matched_units=[MatchedUnit(listing_id="NC-1", plan_id="p", affordability="fit")])
    fixed = with_shown_units(old, ["NC-1", "NC-2", "NC-3", "NC-2"])
    assert [u.listing_id for u in fixed.matched_units] == ["NC-1", "NC-2", "NC-3"]
    assert fixed.matched_units[0].plan_id == "p"  # known plan kept
    assert "عدد الوحدات اللي اتعرضت عليه: 3" in fixed.summary_text


def test_score_event_text_gives_back_the_reason_codes():
    """The broker UI maps these codes to Arabic; the API keeps the codes."""
    from app.services.broker_leads import event_reasons

    text = "Score changed from 5 to 30: confirmed area: +5; human request: +15; timeline 3-12m: +15"
    assert event_reasons(text) == ["confirmed area: +5", "human request: +15", "timeline 3-12m: +15"]
    assert event_reasons("Score changed from 20 to 0: no confirmed scoring factors") == []
    assert event_reasons("down_payment_confirmed") == ["down_payment_confirmed"]
