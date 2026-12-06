"""Off-topic questions, greetings and thanks get fixed replies built in code.

Off-topic turns call no RAG and no LLM and change no slot, score or fallback counter.
Questions about an Egyptian area (schools, families, safety, transport) stay in scope.
"""

import pytest

from app.agent.deps import AgentDeps
from app.agent.graph import RealAgent
from app.agent.nodes import answer, extract
from app.agent.nodes.scope import (
    GREETING,
    GREETING_REPLY,
    OFF_TOPIC,
    OFF_TOPIC_REPLY,
    THANKS,
    THANKS_REPLY,
    classify_message,
)
from app.rag.models import RagHit
from app.services.fakes import FakeFinance, FakeLeadStore, FakeListingRepo
from tests.agents.test_slot_confirmation import _patch_llm, _replay

OFF_TOPIC_MESSAGES = [
    "مين هيكسب ماتش الأهلي والزمالك؟",
    "عايز وصفة مكرونة بالبشاميل",
    "اكتبلي كود بايثون",
    "مين رئيس أمريكا",
    "write me an email to my boss",
]


@pytest.mark.parametrize("text", OFF_TOPIC_MESSAGES)
def test_keyword_rules_find_off_topic(text):
    assert classify_message(text) == OFF_TOPIC


@pytest.mark.parametrize(("text", "kind"), [
    ("أهلاً", GREETING), ("السلام عليكم", GREETING), ("صباح الخير", GREETING),
    ("شكراً", THANKS), ("شكرا جزيلا", THANKS), ("متشكر اوي", THANKS),
])
def test_greetings_and_thanks_are_not_off_topic(text, kind):
    assert classify_message(text) == kind


@pytest.mark.parametrize("text", [
    "التجمع فيه مدارس كويسة؟",
    "الشيخ زايد آمنة للعيلة؟",
    "المواصلات في أكتوبر عاملة ازاي",
    "عايز شقة في الشيخ زايد",
    "البنك الأهلي بيقسط الشقة؟",       # football club word, but a payment question
    "رئيس مجلس إدارة سوديك مين؟",      # politics word, but a developer question
    "عايز أكلم حد من الفريق",
    "ايوه",
    "تمام، شكرًا",                       # may confirm a slot: handled by the agent
    "مقدم ٢ مليون",
])
def test_property_messages_stay_in_scope(text):
    assert classify_message(text) is None


# ------------------------------------------------------------------ through the graph

class Rag:
    def __init__(self):
        self.calls = 0

    def search(self, query, k=4, entity_id=None):
        self.calls += 1
        return [RagHit(text="التجمع فيه مدارس دولية كتير.", doc_id="areas/new_cairo",
                       source_url="https://example.test/new-cairo", score=0.8,
                       title="التجمع", source_title="التجمع الخامس")]


@pytest.fixture
def setup(monkeypatch):
    _patch_llm(monkeypatch)
    rag, store = Rag(), FakeLeadStore()
    agent = RealAgent(AgentDeps(repo=FakeListingRepo(), finance=FakeFinance(), rag=rag,
                                lead_store=store))
    _replay(agent, "conv-scope")  # all slots confirmed, units shown
    return agent, rag, monkeypatch


def _values(agent):
    return agent.graph.get_state({"configurable": {"thread_id": "conv-scope"}}).values


def _forbid_llm(monkeypatch):
    def boom(*_a, **_k):
        raise AssertionError("no LLM call for an off-topic turn")
    monkeypatch.setattr(extract, "chat", boom)
    monkeypatch.setattr(answer.llm, "chat", boom)
    monkeypatch.setattr("app.agent.nodes.respond.llm.chat", boom)


@pytest.mark.parametrize("text", OFF_TOPIC_MESSAGES[:4])
def test_off_topic_turn_gets_the_fixed_reply_and_changes_nothing(setup, text):
    agent, rag, monkeypatch = setup
    before = _values(agent)
    _forbid_llm(monkeypatch)

    turn = agent.run_turn("conv-scope", text)

    assert turn.reply_text == OFF_TOPIC_REPLY
    assert turn.card_listing_ids == [] and turn.sources is None
    assert rag.calls == 0
    after = _values(agent)
    assert after["lead_state"].slots == before["lead_state"].slots
    assert after["lead_state"].score == before["lead_state"].score
    assert after.get("fallback_streak", 0) == before.get("fallback_streak", 0)


def test_extractor_off_topic_intent_also_gets_the_fixed_reply(setup):
    agent, rag, monkeypatch = setup
    before = _values(agent)
    monkeypatch.setattr(extract, "chat", lambda *_a, **_k: {"tool_calls": [{
        "name": extract.TOOL_NAME, "arguments": {"intent": "off_topic"}}]})
    turn = agent.run_turn("conv-scope", "ساعدني في واجب الفيزيا")
    assert turn.reply_text == OFF_TOPIC_REPLY
    assert rag.calls == 0
    assert _values(agent)["lead_state"].score == before["lead_state"].score


def test_thanks_and_greeting_get_a_short_friendly_reply(setup):
    agent, _, monkeypatch = setup
    _forbid_llm(monkeypatch)
    assert agent.run_turn("conv-scope", "شكراً").reply_text == THANKS_REPLY
    assert agent.run_turn("conv-scope", "أهلاً").reply_text == GREETING_REPLY


def test_area_suitability_question_goes_to_answer(setup):
    agent, rag, monkeypatch = setup
    monkeypatch.setattr(extract, "chat", lambda *_a, **_k: {"tool_calls": [{
        "name": extract.TOOL_NAME, "arguments": {"intent": "info"}}]})
    monkeypatch.setattr(answer.llm, "chat",
                        lambda _m: {"content": "أيوه، التجمع فيه مدارس دولية كتير."})
    turn = agent.run_turn("conv-scope", "التجمع فيه مدارس كويسة؟")
    assert turn.reply_text == "أيوه، التجمع فيه مدارس دولية كتير."
    assert rag.calls == 1 and turn.sources
    assert turn.reply_text != OFF_TOPIC_REPLY


def test_after_an_off_topic_turn_the_conversation_continues(setup):
    agent, _, monkeypatch = setup
    agent.run_turn("conv-scope", "اكتبلي كود بايثون")
    monkeypatch.setattr(extract, "chat", lambda *_a, **_k: {"tool_calls": [{
        "name": extract.TOOL_NAME, "arguments": {"intent": "search"}}]})
    turn = agent.run_turn("conv-scope", "وريني وحدات تانية")
    assert turn.card_listing_ids  # slots still confirmed: units are matched
