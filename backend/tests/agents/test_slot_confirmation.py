"""The agent loop bug: stated values must be confirmed, or the agent asks for the area forever.

Replays the real end-to-end trace: area -> down payment -> monthly -> timeline -> purpose.
"""

import os

import pytest

from app.agent.deps import AgentDeps
from app.agent.graph import RealAgent
from app.agent.nodes import ask, extract, respond
from app.agent.nodes.router import ANSWER, ASK, route_conversation
from app.agent.nodes.validate import validate_node
from app.contracts import Intent, LeadState, Slot, SlotPatch, Slots
from app.services.fakes import FakeFinance, FakeLeadStore, FakeListingRepo, FakeRag

# What the extraction LLM returned for each message of the real trace (numbers are
# never taken from the LLM: extract.py parses them from the text in Python).
TRACE = [
    ("عايز شقة في الشيخ زايد", {"intent": "search", "areas": ["sheikh_zayed"]}),
    ("معايا مقدم ٢ مليون", {"intent": "search"}),
    # The real bug labelled this "info" and sent it to the RAG answer node.
    ("والقسط اللي اقدر عليه ٤٠ ألف في الشهر", {"intent": "info"}),
    ("ناوي أشتري خلال ٣ شهور", {"intent": "search", "timeline": "0-3m"}),
    ("للسكن", {"intent": "search", "purpose": "live"}),
]


def _patch_llm(monkeypatch):
    replies = dict(TRACE)

    def fake_extract_chat(messages, tools=None, response_format=None):
        fields = replies.get(messages[-1]["content"], {"intent": "search"})
        return {"tool_calls": [{"name": extract.TOOL_NAME, "arguments": fields}]}

    monkeypatch.setattr(extract, "chat", fake_extract_chat)
    monkeypatch.setattr(ask, "generate_question", lambda slot: ask._fallback_question(slot))
    monkeypatch.setattr(respond.llm, "chat", lambda _m: {"content": "دي وحدات مناسبة ليك."})


def _replay(agent, conversation_id="conv-trace"):
    return [agent.run_turn(conversation_id, text) for text, _ in TRACE]


def _assert_trace(turns):
    first, second, third, fourth, last = turns
    # Turn 1: the area is taken; the agent moves on instead of asking for it again.
    assert first.lead_state.slots.areas == Slot(value=["sheikh_zayed"], confirmed=True)
    assert first.reply_text == ask._fallback_question("down_payment")
    assert first.lead_state.score.value > 0

    assert second.lead_state.slots.down_payment_available_egp == Slot(value=2_000_000, confirmed=True)
    assert second.reply_text == ask._fallback_question("monthly")

    # Turn 3 gives the monthly amount: routed to match, not the RAG answer node.
    assert third.lead_state.slots.monthly_capacity_egp == Slot(value=40_000, confirmed=True)
    assert third.card_listing_ids
    # The reply with cards is the code-built intro, never a guard fallback.
    assert third.reply_text.startswith("دي وحدات") and "الكروت" in third.reply_text

    slots = last.lead_state.slots
    assert slots.timeline == Slot(value="0-3m", confirmed=True)
    assert slots.purpose == Slot(value="live", confirmed=True)
    assert last.lead_state.score.value > 0
    assert fourth.card_listing_ids and last.card_listing_ids
    return last


def test_replay_trace_fills_slots_scores_and_matches(monkeypatch):
    from app.finance.service import RealFinance

    _patch_llm(monkeypatch)
    repo = FakeListingRepo()
    deps = AgentDeps(repo=repo, finance=RealFinance(), rag=FakeRag(), lead_store=FakeLeadStore())
    last = _assert_trace(_replay(RealAgent(deps)))

    # Cards are real listings of the confirmed area.
    for listing_id in last.card_listing_ids:
        assert repo.get(listing_id).area == "sheikh_zayed"
    # 5 area + 10 down payment + 10 monthly + 30 timeline (0-3m), plus affordability.
    assert last.lead_state.score.value >= 55


@pytest.mark.skipif(not os.getenv("DATABASE_URL"),
                    reason="needs DATABASE_URL with ingested listings (scripts/ingest_listings.py)")
def test_replay_trace_against_real_listings(monkeypatch):
    from app.db.listing_repo import RealListingRepo
    from app.finance.service import RealFinance

    repo = RealListingRepo()
    from app.contracts import SearchQuery
    if not repo.search(SearchQuery(area="sheikh_zayed"), limit=1).items:
        pytest.skip("no sheikh_zayed listings in this database (run scripts/ingest_listings.py)")
    _patch_llm(monkeypatch)
    deps = AgentDeps(repo=repo, finance=RealFinance(), rag=FakeRag(), lead_store=FakeLeadStore())
    last = _assert_trace(_replay(RealAgent(deps), "conv-trace-real"))
    for listing_id in last.card_listing_ids:
        assert repo.get(listing_id).area == "sheikh_zayed"


# ----------------------------------------------------------------- validate rules

def _validate(text, patch, slots=None, asked_slot=None):
    state = {
        "user_text": text,
        "slot_patch": patch,
        "asked_slot": asked_slot,
        "lead_state": LeadState(conversation_id="c", lead_id="l", slots=slots or Slots()),
    }
    return validate_node(state)["lead_state"].slots


def test_correction_replaces_the_old_area():
    before = Slots(areas=Slot(value=["sheikh_zayed"], confirmed=True))
    slots = _validate("لا مش زايد، التجمع", SlotPatch(areas=["new_cairo"]), before)
    assert slots.areas == Slot(value=["new_cairo"], confirmed=True)


def test_llm_guess_without_the_customer_saying_it_stays_unconfirmed():
    slots = _validate("عايز حاجة كويسة", SlotPatch(areas=["new_cairo"], purpose="invest"))
    assert slots.areas == Slot(value=["new_cairo"], confirmed=False)
    assert slots.purpose == Slot(value="invest", confirmed=False)


def test_a_guess_never_overwrites_a_confirmed_value():
    before = Slots(areas=Slot(value=["sheikh_zayed"], confirmed=True))
    slots = _validate("عايز حاجة كويسة", SlotPatch(areas=["new_cairo"]), before)
    assert slots.areas == Slot(value=["sheikh_zayed"], confirmed=True)


@pytest.mark.parametrize("reply", ["ايوه", "تمام", "صح", "أيوه"])
def test_bare_affirmation_confirms_the_slot_just_asked(reply):
    before = Slots(areas=Slot(value=["new_cairo"], confirmed=False),
                   purpose=Slot(value="invest", confirmed=False))
    slots = _validate(reply, SlotPatch(), before, asked_slot="area")
    assert slots.areas.confirmed is True
    assert slots.purpose.confirmed is False  # only the asked slot


def test_negative_reply_does_not_confirm():
    before = Slots(areas=Slot(value=["new_cairo"], confirmed=False))
    slots = _validate("لا مش صح", SlotPatch(), before, asked_slot="area")
    assert slots.areas.confirmed is False


def test_bare_amount_answers_the_money_question_just_asked():
    # extract.py files "٢ مليون" with no marker word as the total budget.
    patch = SlotPatch(**extract.extract_financial_values("٢ مليون"))
    assert patch.budget_total_egp == 2_000_000
    slots = _validate("٢ مليون", patch, asked_slot="down_payment")
    assert slots.down_payment_available_egp == Slot(value=2_000_000, confirmed=True)
    assert slots.budget_total_egp.value is None


def test_answer_to_asked_timeline_is_confirmed_without_marker_words():
    slots = _validate("على طول", SlotPatch(timeline="0-3m"), asked_slot="timeline")
    assert slots.timeline == Slot(value="0-3m", confirmed=True)


# ----------------------------------------------------------------- routing (task 2)

def test_info_message_that_gives_a_slot_value_is_not_sent_to_answer():
    state = {
        "lead_state": LeadState(conversation_id="c", lead_id="l"),
        "slot_patch": SlotPatch(intent=Intent.INFO, monthly_capacity_egp=40_000),
    }
    assert route_conversation(state) == ASK


def test_info_question_without_slot_values_still_goes_to_answer():
    state = {
        "lead_state": LeadState(conversation_id="c", lead_id="l"),
        "slot_patch": SlotPatch(intent=Intent.INFO),
    }
    assert route_conversation(state) == ANSWER


# ----------------------------------------------------------------- checkpoint types (task 7)

def test_checkpoint_reads_back_our_types_without_warning_or_blocking(monkeypatch):
    from langgraph.checkpoint.serde import jsonplus

    events = []
    monkeypatch.setattr(jsonplus, "emit_serde_event", events.append)
    _patch_llm(monkeypatch)
    agent = RealAgent(AgentDeps(repo=FakeListingRepo(), finance=FakeFinance(), rag=FakeRag(),
                                lead_store=FakeLeadStore()))
    _replay(agent, "conv-serde")

    values = agent.graph.get_state({"configurable": {"thread_id": "conv-serde"}}).values
    assert isinstance(values["lead_state"], LeadState)
    assert isinstance(values["lead_state"].slots.areas, Slot)
    assert isinstance(values["slot_patch"], SlotPatch)
    ours = [e for e in events if str(e.get("module", "")).startswith("app.")]
    assert ours == []


def test_developer_question_after_the_trace_is_answered_not_matched(monkeypatch):
    from app.rag.models import RagHit

    class SodicRag:
        def search(self, query, k=4, entity_id=None):
            return [RagHit(text="سوديك مطور مقيد في البورصة.", doc_id="dev-sodic",
                           source_url="https://example.test/sodic", score=0.8,
                           title="سوديك (SODIC)", source_title="سوديك (SODIC)")]

    _patch_llm(monkeypatch)
    agent = RealAgent(AgentDeps(repo=FakeListingRepo(), finance=FakeFinance(), rag=SodicRag(),
                                lead_store=FakeLeadStore()))
    _replay(agent, "conv-after")
    # Not in TRACE, so the fake extractor labels it "search"; make it a question.
    monkeypatch.setattr(extract, "chat", lambda *_a, **_k: {
        "tool_calls": [{"name": extract.TOOL_NAME, "arguments": {"intent": "info"}}]})

    turn = agent.run_turn("conv-after", "سوديك كويسة؟")
    assert turn.card_listing_ids == []
    assert turn.sources and turn.sources[0].url == "https://example.test/sodic"
