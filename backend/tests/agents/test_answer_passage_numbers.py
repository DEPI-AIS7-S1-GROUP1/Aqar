"""RAG answers may repeat numbers written in the retrieved passages (bug: "سوديك بتسلم في معادها؟").

Cause found: the answer node accepted the reply (passage numbers authorized), then the
respond node checked it again WITHOUT those numbers and replaced it with the fallback.
Also, "2024 الفترة" was read as 2024 ألف (and "1996 making" as 1996 million).
"""

import logging
from decimal import Decimal
from types import SimpleNamespace

import pytest

from app.agent.deps import AgentDeps
from app.agent.graph import RealAgent
from app.agent.nodes import answer, extract, respond
from app.agent.nodes.guard import NEUTRAL_FALLBACK, numbers_in
from app.contracts import LeadState
from app.rag.models import RagHit
from app.services.fakes import FakeFinance, FakeLeadStore, FakeListingRepo
from tests.agents.test_slot_confirmation import _patch_llm, _replay

QUESTION = "سوديك بتسلم في معادها؟"
PASSAGE = ("سوديك سلّمت أكتر من 13 ألف وحدة، ومرحلة The Estates هتتسلم في 2024، "
           "ونسبة التسليم في المعاد 95%.")


class Rag:
    def __init__(self, hits=None):
        self.hits = hits if hits is not None else [RagHit(
            text=PASSAGE, doc_id="developers/sodic", source_url="https://example.test/sodic",
            score=0.9, title="سوديك (SODIC)", source_title="سوديك (SODIC)")]

    def search(self, query, k=4, entity_id=None):
        return list(self.hits)


def _deps(rag=None):
    return SimpleNamespace(rag=rag or Rag(), repo=SimpleNamespace(get=lambda _id: None),
                           finance=None)


def _turn(monkeypatch, reply, rag=None):
    """answer node, then respond node: the path a real turn takes."""
    monkeypatch.setattr(answer.llm, "chat", lambda _m: {"content": reply})
    deps = _deps(rag)
    state = answer.answer_node({"lead_state": LeadState(conversation_id="c", lead_id="l"),
                                "user_text": QUESTION}, deps=deps)
    return respond.respond_node(state, deps=deps)


@pytest.mark.parametrize("reply", [
    "أيوه، مرحلة The Estates هتتسلم في 2024.",
    "أيوه، مرحلة The Estates هتتسلم في ٢٠٢٤ ونسبة التسليم في المعاد ٩٥٪.",  # Arabic digits
    "سوديك سلمت أكتر من 13 ألف وحدة.",
    "سوديك سلمت أكتر من 13,000 وحدة.",  # same number, other spelling
])
def test_delivery_year_and_numbers_from_the_passage_pass_answer_and_respond(monkeypatch, reply):
    out = _turn(monkeypatch, reply)
    assert out["reply_text"] == reply
    assert not out.get("guard_fallback")
    assert out["sources"]


def test_an_invented_year_or_price_is_still_blocked(monkeypatch, caplog):
    caplog.set_level(logging.INFO, logger="app.agent.nodes.respond")
    out = _turn(monkeypatch, "هتتسلم في 2026 وسعر المتر 60 ألف.")
    assert out["reply_text"] == NEUTRAL_FALLBACK
    assert out["guard_fallback"] is True
    assert "answer: hits=1 top_score=0.900 guard=blocked:unsupported_number fallback=True" in caplog.text


def test_one_answer_log_line_per_turn_without_user_text(monkeypatch, caplog):
    caplog.set_level(logging.INFO, logger="app.agent.nodes.respond")
    _turn(monkeypatch, "أيوه، هتتسلم في 2024.")
    lines = [r.getMessage() for r in caplog.records if r.getMessage().startswith("answer:")]
    assert lines == ["answer: hits=1 top_score=0.900 guard=pass fallback=False"]
    assert QUESTION not in caplog.text and "سوديك" not in caplog.text


def test_no_hits_logs_zero_and_no_score(monkeypatch, caplog):
    caplog.set_level(logging.INFO, logger="app.agent.nodes.respond")
    _turn(monkeypatch, "x", rag=Rag(hits=[]))
    assert "answer: hits=0 top_score=none guard=pass fallback=False" in caplog.text


@pytest.mark.parametrize(("text", "values"), [
    ("سنة 2024 الفترة دي", [2024]),          # "الف..." starts a word: not ألف
    ("تأسست 1996 making it old", [1996]),    # "m..." starts a word: not million
    ("أكتر من 13 ألف وحدة", [13_000]),
    ("2.5 مليون جنيه", [2_500_000]),
    ("٢٠٢٤", [2024]),
])
def test_scale_words_only_count_as_whole_words(text, values):
    assert numbers_in(text) == [Decimal(v) for v in values]


def test_sodic_question_through_the_graph_is_answered(monkeypatch):
    _patch_llm(monkeypatch)
    agent = RealAgent(AgentDeps(repo=FakeListingRepo(), finance=FakeFinance(), rag=Rag(),
                                lead_store=FakeLeadStore()))
    _replay(agent, "conv-sodic")
    monkeypatch.setattr(extract, "chat", lambda *_a, **_k: {"tool_calls": [{
        "name": extract.TOOL_NAME, "arguments": {"intent": "search"}}]})
    monkeypatch.setattr(answer.llm, "chat",
                        lambda _m: {"content": "أيوه، مرحلة The Estates هتتسلم في 2024."})

    turn = agent.run_turn("conv-sodic", QUESTION)
    assert turn.reply_text == "أيوه، مرحلة The Estates هتتسلم في 2024."
    assert turn.card_listing_ids == []
    assert turn.sources

    # The next turn starts clean: passage numbers do not carry over.
    state = agent.graph.get_state({"configurable": {"thread_id": "conv-sodic"}}).values
    assert state["authorized_numbers"]
    monkeypatch.setattr(extract, "chat", lambda *_a, **_k: {"tool_calls": [{
        "name": extract.TOOL_NAME, "arguments": {"intent": "search"}}]})
    agent.run_turn("conv-sodic", "تمام")
    after = agent.graph.get_state({"configurable": {"thread_id": "conv-sodic"}}).values
    assert after["authorized_numbers"] == [] and after["answer_stats"] is None
