"""Feedback round 1 (team testing on the live site): regression tests.

Transcripts A-F replay the real conversations (data/feedback_round1.json) through the
whole graph with a fake extraction LLM that understands nothing ({"intent": "search"}),
so every slot value below is read by code. The other tests pin the pieces: area
spellings, ask templates, the explain intent, low amounts, the total-budget slot,
LLM calls per turn, the timing log, the OpenAI provider and the "دار" name.
"""

from __future__ import annotations

import logging

import pytest

from app.agent import feedback_eval, llm, phrases
from app.agent.deps import AgentDeps
from app.agent.graph import RealAgent
from app.agent.nodes import answer, ask, extract, respond
from app.agent.nodes.handoff import build_lead_brief
from app.agent.nodes.scope import OFF_TOPIC_REPLY
from app.agent.nodes.score import calculate_score
from app.agent.normalize import find_areas
from app.contracts import CONTRACTS_VERSION, Intent, LeadState, Slot, Slots
from app.finance.service import RealFinance
from app.services.fakes import FakeLeadStore, FakeListingRepoWithPlans

CASES = feedback_eval.load_cases()


class _Rag:
    def __init__(self):
        self.calls = 0

    def search(self, *_a, **_k):
        self.calls += 1
        return []


@pytest.fixture
def llm_calls(monkeypatch):
    """A fake extraction LLM that extracts nothing; respond/answer must not call one."""
    calls: list[str] = []

    def fake_extract(messages, tools=None, response_format=None):
        calls.append("extract")
        return {"tool_calls": [{"name": extract.TOOL_NAME, "arguments": {"intent": "search"}}]}

    def no_llm(*_a, **_k):
        raise AssertionError("no LLM call expected here")

    monkeypatch.setattr(extract, "chat", fake_extract)
    monkeypatch.setattr(respond.llm, "chat", no_llm)
    monkeypatch.setattr(answer.llm, "chat", no_llm)
    return calls


@pytest.fixture
def rag():
    return _Rag()


@pytest.fixture
def agent(llm_calls, rag):
    return RealAgent(AgentDeps(repo=FakeListingRepoWithPlans(), finance=RealFinance(),
                               rag=rag, lead_store=FakeLeadStore()))


# ---------- the transcripts ----------

@pytest.mark.parametrize("case", CASES, ids=[c["id"] for c in CASES])
def test_feedback_transcript(agent, rag, case):
    results = feedback_eval.run_case(agent, case, f"feedback-{case['id']}")
    failed = [f"{r.say!r}: {'; '.join(r.problems)}" for r in results if not r.passed]
    assert not failed, failed
    assert rag.calls == 0  # term questions and slot answers never go to RAG


def test_transcript_a_next_message_is_the_budget_question_not_the_area_one(agent):
    turn = agent.run_turn("a", CASES[0]["turns"][0]["say"])
    assert turn.lead_state.slots.areas == Slot(value=["october_6"], confirmed=True)
    assert turn.lead_state.slots.budget_total_egp.value == 10_000_000
    assert turn.reply_text == "الـ١٠ مليون دول ميزانيتك كلها كاش، ولا ده المقدم؟"


def test_budget_question_is_asked_once_then_down_payment_path(agent):
    agent.run_turn("a2", CASES[0]["turns"][0]["say"])
    turn = agent.run_turn("a2", phrases.BUDGET_KIND_DOWN_CHIP)
    slots = turn.lead_state.slots
    assert slots.down_payment_available_egp == Slot(value=10_000_000, confirmed=True)
    assert slots.budget_total_egp.value is None
    assert turn.reply_text == ask._FALLBACKS["monthly"]


def test_unclear_budget_answer_keeps_the_total_budget_and_never_loops(agent):
    agent.run_turn("a3", CASES[0]["turns"][0]["say"])
    turn = agent.run_turn("a3", "ايوه")
    assert turn.lead_state.slots.budget_total_egp == Slot(value=10_000_000, confirmed=True)
    assert "ميزانيتك كلها كاش" not in turn.reply_text


def test_cash_path_matches_units_within_the_budget_without_installment(agent):
    agent.run_turn("cash", "عايز شقة في التجمع في حدود ٢ مليون")
    turn = agent.run_turn("cash", "التجمع")
    assert turn.card_listing_ids == ["NC-001"]  # NC-006 costs 2.1M
    entry = turn.lead_state.affordability[0]
    assert entry.status == "fit" and entry.flags == ["cash_budget"]
    assert turn.lead_state.slots.monthly_capacity_egp.value is None


# ---------- 1) ask templates: fixed words, never the same twice in a row ----------

def test_every_ask_slot_has_at_least_two_wordings_except_the_one_time_budget_question():
    for slot, options in phrases.ASK_TEMPLATES.items():
        assert len(options) >= (1 if slot == "budget_kind" else 2), slot
        assert len(set(options)) == len(options)


def test_templates_never_ask_what_a_word_means():
    for options in phrases.ASK_TEMPLATES.values():
        for text in options:
            assert "معناه" not in text and "ده متاح" not in text


def test_three_unanswered_asks_use_three_different_wordings(agent):
    agent.run_turn("loop", "6 اكتوبر")
    replies = [agent.run_turn("loop", "مش متأكد والله").reply_text for _ in range(3)]
    assert len(set(replies)) == 3
    assert all(r in phrases.ASK_TEMPLATES["down_payment"] for r in replies)


def test_ask_node_makes_no_llm_call(agent, llm_calls):
    agent.run_turn("rules", "6 اكتوبر")
    agent.run_turn("rules", "مليون")
    assert llm_calls == []  # short slot answers are read by rules alone


# ---------- 3) area names ----------

@pytest.mark.parametrize(("text", "area"), [
    ("اكتوبر", "october_6"), ("أكتوبر", "october_6"), ("6 اكتوبر", "october_6"),
    ("٦ أكتوبر", "october_6"), ("السادس من أكتوبر", "october_6"), ("6 October", "october_6"),
    ("التجمع", "new_cairo"), ("التجمع الخامس", "new_cairo"), ("القاهرة الجديدة", "new_cairo"),
    ("القاهره الجديده", "new_cairo"), ("el tagamo3", "new_cairo"), ("New Cairo", "new_cairo"),
    ("زايد", "sheikh_zayed"), ("الشيخ زايد", "sheikh_zayed"), ("sheikh zayed", "sheikh_zayed"),
    ("العاصمة الإدارية", "new_capital"), ("العاصمه الاداريه", "new_capital"),
    ("new capital", "new_capital"), ("مستقبل سيتي", "mostakbal_city"),
    ("mostakbal city", "mostakbal_city"), ("الساحل الشمالي", "north_coast_ras_el_hekma"),
    ("راس الحكمة", "north_coast_ras_el_hekma"), ("المعادي", "maadi"), ("maadi", "maadi"),
    ("عايزة شقة في 6 اكتوبر", "october_6"), ("ساكن فاكتوبر", "october_6"),
])
def test_area_spellings(text, area):
    assert find_areas(text) == [area]


@pytest.mark.parametrize("text", ["حدائق أكتوبر", "التجمع الأول", "الدور الخامس",
                                  "استثمار للمستقبل", "القاهرة الكبرى"])
def test_other_places_and_plain_words_are_not_areas(text):
    assert find_areas(text) == []


def test_every_area_chip_maps_back_to_its_area():
    for area_id, label in phrases.AREA_CHIPS:
        assert find_areas(label) == [area_id]


@pytest.mark.parametrize("text", ["القاهرة الكبرى", "أي مكان", "مش عارف"])
def test_too_broad_area_gets_the_chips_and_never_loops(agent, text):
    first = agent.run_turn(f"broad-{text}", text)
    second = agent.run_turn(f"broad-{text}", text)
    assert first.quick_replies and "التجمع" in first.quick_replies
    assert second.quick_replies and first.reply_text != second.reply_text


# ---------- 4) numbers ----------

@pytest.mark.parametrize(("text", "asked", "field", "value"), [
    ("50000", "down_payment", "down_payment_available_egp", 50_000),
    ("٥٠٠٠ جنيه", "down_payment", "down_payment_available_egp", 5_000),
    ("5000 جنيه فالشهر", "down_payment", "monthly_capacity_egp", 5_000),
    ("٢٠ ألف", "monthly", "monthly_capacity_egp", 20_000),
    ("20 الف", "monthly", "monthly_capacity_egp", 20_000),
    ("30k", "monthly", "monthly_capacity_egp", 30_000),
    ("مليون ونص", "down_payment", "down_payment_available_egp", 1_500_000),
])
def test_clear_numbers_answer_the_asked_slot(text, asked, field, value):
    patch = extract.rule_patch(text, asked)
    assert patch is not None and getattr(patch, field) == value


def test_area_digits_are_not_money():
    patch = extract.rule_patch("عايزة شقة في 6 اكتوبر", "down_payment")
    assert patch.down_payment_available_egp is None and patch.areas == ["october_6"]


def test_low_installment_note_uses_the_real_lowest_installment(agent):
    agent.run_turn("low", "6 اكتوبر")
    agent.run_turn("low", "مليون")
    turn = agent.run_turn("low", "٥٠٠٠ جنيه فالشهر")
    assert turn.lead_state.slots.monthly_capacity_egp == Slot(value=5_000, confirmed=True)
    # OC-003: 950,000, 5% down, 10 years monthly -> 7,520.83 a month, shown rounded up.
    assert "أقل قسط شهري متاح عندنا دلوقتي في أكتوبر حوالي ٧٦٠٠ جنيه" in turn.reply_text
    assert not turn.lead_state.failures.guard_rejections


# ---------- 5) explain ----------

@pytest.mark.parametrize(("text", "asked", "term"), [
    ("المقدم ده معناه إيه؟", None, "مقدم"),
    ("يعني إيه قسط؟", None, "قسط"),
    ("يعني اي معناه اي", "down_payment", "مقدم"),
    ("مش فاهم", "monthly", "قسط"),
    ("يعني ايه تقسيط", None, "تقسيط"),
    ("دفعة الاستلام معناها ايه", None, "دفعة استلام"),
    ("يعني ايه سنين السداد؟", None, "سنين السداد"),
    ("كاش يعني ايه", None, "كاش"),
])
def test_explain_terms(text, asked, term):
    assert phrases.explain_terms(text, asked) == [term]


@pytest.mark.parametrize("text", ["مقدم ٢ مليون", "عايز شقة في التجمع", "يعني 5 مليون"])
def test_slot_answers_are_not_explain_questions(text):
    assert phrases.explain_terms(text, "down_payment") == []


def test_explain_turn_calls_no_llm_and_no_rag(agent, llm_calls, rag):
    agent.run_turn("explain", "6 اكتوبر")
    turn = agent.run_turn("explain", "يعني إيه قسط؟")
    assert phrases.DEFINITIONS["قسط"] in turn.reply_text
    assert llm_calls == [] and rag.calls == 0


def test_explain_intent_is_in_the_contract():
    assert Intent("explain") is Intent.EXPLAIN
    assert CONTRACTS_VERSION == "v2.4"


# ---------- 6) speed ----------

def test_slot_path_makes_at_most_one_llm_call_per_turn(agent, llm_calls):
    turns = ["انا معايا حوالي 10 مليون و عايزة اسكن في اكتوبر في مكان كويس",
             "ميزانيتي كلها كاش", "خلال سنة", "للسكن"]
    for text in turns:
        before = len(llm_calls)
        agent.run_turn("speed", text)
        assert len(llm_calls) - before <= 1


def test_each_turn_logs_time_per_node_without_user_text(agent, caplog):
    caplog.set_level(logging.INFO, logger="app.agent.graph")
    secret = "6 اكتوبر"
    agent.run_turn("timing", secret)
    lines = [r.getMessage() for r in caplog.records if r.name == "app.agent.graph"]
    assert any(line.startswith("agent node=validate ms=") for line in lines)
    turn_line = next(line for line in lines if line.startswith("agent turn:"))
    assert "extract=rules" in turn_line and "llm_calls=0" in turn_line and "total_ms=" in turn_line
    assert all(secret not in line for line in lines)


# ---------- 2) budget in score and brief ----------

def _state(**slots):
    return LeadState(conversation_id="c", lead_id="l", slots=Slots(**{
        name: Slot(value=value, confirmed=True) for name, value in slots.items()}))


def test_confirmed_total_budget_scores_like_down_payment_plus_installment():
    cash = calculate_score(_state(budget_total_egp=5_000_000))
    installments = calculate_score(_state(down_payment_available_egp=1e6,
                                          monthly_capacity_egp=2e4))
    both = calculate_score(_state(budget_total_egp=5e6, down_payment_available_egp=1e6,
                                  monthly_capacity_egp=2e4))
    assert cash.value == installments.value == both.value == 20


def test_lead_brief_shows_the_cash_budget_and_skips_installment_questions():
    brief = build_lead_brief({"lead_state": _state(areas=["october_6"],
                                                   budget_total_egp=10_000_000)})
    assert brief.confirmed.budget_total_egp == 10_000_000
    assert "ميزانيته الكلية 10,000,000 جنيه (كاش)" in brief.summary_text
    assert "ما المقدم المتاح؟" not in brief.open_questions


# ---------- 7) providers ----------

def test_openai_provider_uses_its_own_key_and_model(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "openai")
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    monkeypatch.setenv("OPENAI_MODEL", "some-openai-model")
    monkeypatch.delenv("OPENAI_BASE_URL", raising=False)
    assert llm._get_provider_config() == ("openai", "test-key", None, "some-openai-model")


def test_gemini_stays_the_default_provider(monkeypatch):
    monkeypatch.delenv("LLM_PROVIDER", raising=False)
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    assert llm._get_provider_config()[0] == "gemini"


def test_missing_openai_key_is_a_clear_error(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "openai")
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    with pytest.raises(llm.LLMError, match="OPENAI_API_KEY"):
        llm._get_provider_config()


# ---------- 8) the name ----------

def test_off_topic_reply_uses_the_new_name():
    assert "مساعد دار" in OFF_TOPIC_REPLY and "AqarAI" not in OFF_TOPIC_REPLY
