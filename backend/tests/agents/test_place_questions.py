"""Questions about a place or a developer go to answer, not match (manual test bug).

"الشيخ زايد كويسة للعيلة؟" named the area already confirmed and got the same cards
again. A question that changes no slot is answered; a NEW area or new numbers still
go through the slot flow.
"""

import pytest

from app.agent.deps import AgentDeps
from app.agent.graph import RealAgent
from app.agent.nodes import extract
from app.agent.nodes.router import (
    ANSWER,
    ASK,
    MATCH,
    is_place_question,
    route_conversation,
)
from app.contracts import Intent, LeadState, Slot, SlotPatch, Slots
from app.rag.models import RagHit
from app.services.fakes import FakeFinance, FakeLeadStore, FakeListingRepo
from tests.agents.test_slot_confirmation import _patch_llm, _replay

COMPLETE = Slots(
    areas=Slot(value=["sheikh_zayed"], confirmed=True),
    down_payment_available_egp=Slot(value=2_000_000, confirmed=True),
    monthly_capacity_egp=Slot(value=40_000, confirmed=True),
)


def _route(text, patch=None, changed=(), intent=Intent.SEARCH):
    patch = patch or SlotPatch()
    patch = patch.model_copy(update={"intent": intent})
    return route_conversation({
        "lead_state": LeadState(conversation_id="c", lead_id="l", slots=COMPLETE),
        "user_text": text,
        "slot_patch": patch,
        "changed_slots": list(changed),
    })


# ------------------------------------------------------------- answered

@pytest.mark.parametrize(("text", "patch"), [
    ("الشيخ زايد كويسة للعيلة؟", SlotPatch(areas=["sheikh_zayed"])),  # same area as confirmed
    ("احكيلي عن شركة بالم هيلز", SlotPatch()),
    ("سوديك بتسلم في معادها؟", SlotPatch()),
    ("زايد فيها مدارس كويسة", SlotPatch(areas=["sheikh_zayed"])),
    ("ايه رأيك في المنطقة دي", SlotPatch()),
])
def test_place_or_developer_question_without_slot_change_goes_to_answer(text, patch):
    assert _route(text, patch) == ANSWER


def test_same_numbers_repeated_in_a_question_are_not_a_change():
    patch = SlotPatch(areas=["sheikh_zayed"], down_payment_available_egp=2_000_000)
    assert _route("بمقدم ٢ مليون الشيخ زايد مناسبة؟", patch) == ANSWER


# ------------------------------------------------------------- slot flow as before

def test_question_with_a_new_area_keeps_the_slot_flow():
    assert _route("طب والتجمع كويس؟", SlotPatch(areas=["new_cairo"]), changed=["areas"]) == MATCH


def test_question_with_new_numbers_keeps_the_slot_flow():
    patch = SlotPatch(down_payment_available_egp=3_000_000)
    assert _route("طب لو المقدم ٣ مليون مناسب؟", patch,
                  changed=["down_payment_available_egp"]) == MATCH


def test_a_question_asking_for_units_is_a_search():
    assert _route("عندكم شقق أرخص في زايد؟", SlotPatch(areas=["sheikh_zayed"])) == MATCH


def test_plain_statement_is_unchanged():
    assert _route("وريني وحدات تانية في زايد", SlotPatch(areas=["sheikh_zayed"])) == MATCH
    empty = route_conversation({"lead_state": LeadState(conversation_id="c", lead_id="l"),
                                "user_text": "عايز شقة في الشيخ زايد",
                                "slot_patch": SlotPatch(areas=["sheikh_zayed"]),
                                "changed_slots": ["areas"]})
    assert empty == ASK


def test_without_changed_slots_the_patch_is_compared_to_confirmed_values():
    # Direct callers that do not run the validate node.
    base = {"lead_state": LeadState(conversation_id="c", lead_id="l", slots=COMPLETE),
            "user_text": "الشيخ زايد كويسة للعيلة؟"}
    same = route_conversation({**base, "slot_patch": SlotPatch(areas=["sheikh_zayed"])})
    new = route_conversation({**base, "slot_patch": SlotPatch(areas=["new_cairo"])})
    assert same == ANSWER and new == MATCH


@pytest.mark.parametrize(("text", "expected"), [
    ("الشيخ زايد كويسة للعيلة؟", True),
    ("احكيلي عن شركة بالم هيلز", True),
    ("سوديك بتسلم في معادها؟", True),
    ("الأمان في التجمع عامل ازاي", True),
    ("عايز شقة في الشيخ زايد", False),
    ("للسكن", False),
    ("عندكم وحدات تانية؟", False),
])
def test_is_place_question(text, expected):
    assert is_place_question(text) is expected


# ------------------------------------------------------------- through the graph

def test_area_question_after_the_trace_is_answered_not_matched(monkeypatch):
    class Rag:
        def search(self, query, k=4, entity_id=None):
            return [RagHit(text="الشيخ زايد فيها مدارس دولية ونوادي.", doc_id="area-zayed",
                           source_url="https://example.test/zayed", score=0.8,
                           title="الشيخ زايد", source_title="الشيخ زايد")]

    _patch_llm(monkeypatch)
    agent = RealAgent(AgentDeps(repo=FakeListingRepo(), finance=FakeFinance(), rag=Rag(),
                                lead_store=FakeLeadStore()))
    _replay(agent, "conv-place")
    # The extractor reads the area again and labels the message "search" (the real bug).
    monkeypatch.setattr(extract, "chat", lambda *_a, **_k: {"tool_calls": [{
        "name": extract.TOOL_NAME,
        "arguments": {"intent": "search", "areas": ["sheikh_zayed"]}}]})
    monkeypatch.setattr("app.agent.nodes.answer.llm.chat",
                        lambda _m: {"content": "زايد فيها مدارس دولية ونوادي."})

    turn = agent.run_turn("conv-place", "الشيخ زايد كويسة للعيلة؟")
    assert turn.card_listing_ids == []
    assert turn.reply_text == "زايد فيها مدارس دولية ونوادي."
    assert turn.sources and turn.sources[0].url == "https://example.test/zayed"
