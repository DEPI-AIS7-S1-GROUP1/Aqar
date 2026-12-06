"""Number guard fallbacks seen in the browser test (round 3, bug 1).

Each sourced number must pass; an invented price must still be rejected.
"""

import logging
from datetime import UTC, datetime
from types import SimpleNamespace

from app.agent.nodes import answer, respond
from app.agent.nodes.guard import (
    NEUTRAL_FALLBACK,
    SAFE_FALLBACK,
    generate_guarded,
    numbers_in,
    validate_response,
)
from app.agent.nodes.match import card_intro, match_node
from app.contracts import LeadState, Listing, ListingPage, Slot, Slots
from app.rag.models import RagHit


def _lead(slots: Slots | None = None) -> LeadState:
    return LeadState(conversation_id="c", lead_id="l", slots=slots or Slots())


# ------------------------------------------------------------- (b) listing IDs

def test_listing_ids_are_not_numeric_facts():
    for text in ("الوحدة SZ-005 مناسبة.", "قارن NC-014 و SZ-005، الاتنين في الكروت"):
        assert validate_response(text).accepted, text


def test_invented_price_next_to_an_id_is_still_rejected():
    verdict = validate_response("الوحدة SZ-005 سعرها 3,500,000 جنيه")
    assert not verdict.accepted
    assert verdict.reason == "unsupported_number"
    assert verdict.token == "3,500,000"


def test_currency_code_is_not_mistaken_for_an_id():
    assert not validate_response("السعر EGP-5000000").accepted


# ------------------------------------------------------------- (a) card intro

def test_card_intro_is_built_in_code_without_numbers():
    zayed = Slots(areas=Slot(value=["sheikh_zayed"], confirmed=True))
    assert card_intro(zayed, True) == "دي وحدات في الشيخ زايد ممكن تناسبك، التفاصيل في الكروت."
    october = Slots(areas=Slot(value=["october_6"], confirmed=True))
    assert not numbers_in(card_intro(october, True))
    assert card_intro(zayed, False) == "دي وحدات ممكن تناسبك، التفاصيل في الكروت."


def _listing(listing_id: str) -> Listing:
    return Listing(listing_id=listing_id, source_url="https://example.test/u",
                   collected_at=datetime.now(UTC), collected_by="fixture", area="sheikh_zayed",
                   developer="dev", price_egp=5_000_000, area_sqm=120, down_payment_pct=10,
                   years=8, frequency="monthly")


class _Repo:
    def __init__(self, ids):
        self.items = {i: _listing(i) for i in ids}

    def search(self, query, limit=12, offset=0):
        items = list(self.items.values()) if query.area in (None, "sheikh_zayed") else []
        return ListingPage(items=items, total=len(items), limit=limit, offset=offset)

    def get(self, listing_id):
        return self.items.get(listing_id)

    def plans_for(self, listing_id):
        return []


def test_reply_with_cards_never_reaches_the_llm_and_passes_the_guard(monkeypatch):
    def no_llm(_messages):
        raise AssertionError("the card intro must not be written by the LLM")

    monkeypatch.setattr(respond.llm, "chat", no_llm)
    slots = Slots(areas=Slot(value=["sheikh_zayed"], confirmed=True),
                  down_payment_available_egp=Slot(value=2_000_000, confirmed=True),
                  monthly_capacity_egp=Slot(value=40_000, confirmed=True))
    deps = SimpleNamespace(repo=_Repo(["SZ-005", "SZ-006", "SZ-007"]), finance=None)
    state = match_node({"lead_state": _lead(slots)}, deps=deps)
    out = respond.respond_node(state, deps=deps)
    assert out["card_listing_ids"] == ["SZ-005", "SZ-006", "SZ-007"]
    assert out["reply_text"] == "دي وحدات في الشيخ زايد ممكن تناسبك، التفاصيل في الكروت."
    assert not out.get("guard_fallback")
    assert out["fallback_streak"] == 0


# ------------------------------------------------------------- (c) RAG passages

class _Rag:
    def search(self, query, k=4, entity_id=None):
        return [RagHit(text="سوديك اتأسست سنة 1996 ومقيدة في البورصة.", doc_id="dev-sodic",
                       source_url="https://example.test/sodic", score=0.9,
                       title="سوديك (SODIC)", source_title="سوديك (SODIC)")]


def _answer(monkeypatch, reply):
    monkeypatch.setattr(answer.llm, "chat", lambda _m: {"content": reply})
    return answer.answer_node({"lead_state": _lead(), "user_text": "سوديك بتسلم في معادها؟"},
                              deps=SimpleNamespace(rag=_Rag()))


def test_answer_may_repeat_a_number_from_the_retrieved_passage(monkeypatch):
    result = _answer(monkeypatch, "سوديك شركة قديمة، اتأسست سنة 1996.")
    assert result["reply_text"] == "سوديك شركة قديمة، اتأسست سنة 1996."
    assert result["guard_fallback"] is False
    assert result["sources"]


def test_answer_with_an_invented_price_is_still_rejected(monkeypatch):
    result = _answer(monkeypatch, "سوديك اتأسست سنة 1996 وأسعارها بتبدأ من 4 مليون.")
    assert result["reply_text"] == SAFE_FALLBACK
    assert result["guard_fallback"] is True
    assert result["sources"] is None


# ------------------------------------------------------------- logging

def test_rejection_logs_reason_and_token_only(caplog):
    customer_text = "اسمي أحمد ورقمي 01012345678"
    with caplog.at_level(logging.WARNING, logger="app.agent.nodes.guard"):
        generate_guarded(lambda _retry: "السعر 2500000", _lead(), where="answer")
    logged = " ".join(r.getMessage() for r in caplog.records)
    assert "reason=unsupported_number" in logged and "token='2500000'" in logged
    assert "answer" in logged
    assert customer_text not in logged and "السعر" not in logged


# ------------------------------------------------------------- fallback wording

def test_fallback_offers_a_broker_only_after_fallbacks_in_a_row(monkeypatch):
    monkeypatch.setattr(respond.llm, "chat", lambda _m: {"content": "السعر 999"})
    services = SimpleNamespace(repo=SimpleNamespace(get=lambda _id: None), finance=None)
    first = respond.respond_node({"lead_state": _lead()}, deps=services)
    assert first["reply_text"] == NEUTRAL_FALLBACK
    assert "وسيط" not in first["reply_text"]
    second = respond.respond_node({"lead_state": _lead(), "fallback_streak": 1}, deps=services)
    assert second["reply_text"] == SAFE_FALLBACK

    # A good reply resets the streak.
    monkeypatch.setattr(respond.llm, "chat", lambda _m: {"content": "تحب تشوف وحدات تانية؟"})
    good = respond.respond_node({"lead_state": _lead(), "fallback_streak": 1}, deps=services)
    assert good["reply_text"] == "تحب تشوف وحدات تانية؟"
    assert good["fallback_streak"] == 0
