from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from app.agent.nodes import answer, respond
from app.agent.nodes.guard import (
    HANDOFF_AFTER_FALLBACKS,
    NEUTRAL_FALLBACK,
    SAFE_FALLBACK,
    generate_guarded,
    validate_response,
)
from app.contracts import LeadState, Listing, Slot, Slots
from app.rag.models import RagHit


def _state(*, slots=None, **kwargs):
    return LeadState(conversation_id="conversation-test", lead_id="lead-test", slots=slots or Slots(), **kwargs)


def test_guard_rejects_an_invented_number_and_expanded_number():
    state = _state()
    assert not validate_response("السعر 2500000 جنيه", lead_state=state).accepted
    assert not validate_response("السعر 2.5 million", lead_state=state).accepted


@pytest.mark.parametrize("display", ["1,500,000", "١٬٥٠٠٬٠٠٠", "1.5 million"])
def test_guard_accepts_number_with_real_resolved_placeholder_provenance(display):
    result = validate_response(f"السعر {display}", authorized_values=[1_500_000])
    assert result.accepted


def test_guard_accepts_number_from_confirmed_slot_only():
    state = _state(slots=Slots(monthly_capacity_egp=Slot(value=30_000, confirmed=True)))
    assert validate_response("القسط المناسب 30,000", lead_state=state).accepted
    unconfirmed = _state(slots=Slots(monthly_capacity_egp=Slot(value=30_000, confirmed=False)))
    assert not validate_response("القسط المناسب 30,000", lead_state=unconfirmed).accepted


def test_unresolved_placeholder_is_rejected():
    verdict = validate_response("السعر {price:missing-unit}")
    assert not verdict.accepted
    assert verdict.reason == "unresolved_placeholder"


def test_phone_and_email_are_removed_from_response():
    verdict = validate_response("تواصل على 01012345678 أو agent@example.test")
    assert verdict.accepted
    assert "01012345678" not in verdict.text
    assert "agent@example.test" not in verdict.text
    assert "[تم حذف بيانات التواصل]" in verdict.text


def test_arabic_indic_digits_are_detected_and_validated():
    assert not validate_response("المساحة ١٢٥ متر").accepted
    assert validate_response("المقدم ٣٠٬٠٠٠", authorized_values=[30_000]).accepted
    assert not validate_response("المقدم٣٠٠٠٠").accepted
    assert not validate_response("القيمة 1e5", authorized_values=[1, 5]).accepted


def test_second_guard_rejection_returns_safe_fallback_and_increments_twice():
    state = _state()
    attempts = []

    def generate(retry):
        attempts.append(retry)
        return "السعر 2500000"

    reply, updated, fallback = generate_guarded(generate, state)

    assert attempts == [False, True]
    assert fallback
    assert reply == SAFE_FALLBACK
    assert "2500000" not in reply
    assert updated.failures.guard_rejections == 2


def test_retry_can_recover_after_one_rejection_and_counts_failure():
    state = _state()
    replies = iter(["التقسيط 9 سنوات", "أقدر أساعدك في تفاصيل الوحدة"])
    result, updated, fallback = generate_guarded(lambda _retry: next(replies), state)
    assert result == "أقدر أساعدك في تفاصيل الوحدة"
    assert not fallback
    assert updated.failures.guard_rejections == 1


def test_response_placeholder_uses_listing_repo_value():
    listing = Listing(
        listing_id="NC-014", source_url="https://example.test/unit",
        collected_at=datetime.now(UTC), collected_by="fixture", area="new_cairo",
        developer="dev-test", price_egp=1_500_000, area_sqm=100,
        down_payment_pct=10, years=5, frequency="monthly",
    )

    class Repo:
        def get(self, listing_id):
            return listing if listing_id == "NC-014" else None

    services = SimpleNamespace(repo=Repo(), finance=None)
    lead_state = _state()
    text, values, resolved = respond.resolve_placeholders(
        "السعر {price:NC-014}", {"card_listing_ids": ["NC-014"]}, lead_state, services
    )
    assert text == "السعر 1,500,000"
    assert values == [1_500_000]
    assert resolved
    assert validate_response(text, authorized_values=values).accepted


def test_respond_rejects_unresolved_placeholders_and_returns_fallback(monkeypatch):
    monkeypatch.setattr(respond.llm, "chat", lambda _messages: {"content": "سعر {price:bad-id}"})
    state = _state()
    services = SimpleNamespace(repo=SimpleNamespace(get=lambda _id: None), finance=None)
    result = respond.respond_node({"lead_state": state}, deps=services)
    # First fallback in a row: a neutral line, no broker offer yet.
    assert result["reply_text"] == NEUTRAL_FALLBACK
    assert result["fallback_streak"] == 1
    assert result["lead_state"].failures.guard_rejections == 2
    assert result["guard_fallback"]
    # The next one in a row offers the broker.
    again = respond.respond_node({"lead_state": state, "fallback_streak": 1}, deps=services)
    assert again["reply_text"] == SAFE_FALLBACK
    assert again["fallback_streak"] == HANDOFF_AFTER_FALLBACKS


def test_answer_uses_rag_and_includes_source_title(monkeypatch):
    hit = RagHit(
        text="المشروع يوفر وحدات سكنية وخدمات متنوعة.", doc_id="doc-test",
        source_url="https://example.test/guide", score=0.9, title="دليل المشروع",
    )

    class Rag:
        def search(self, query, k=4, entity_id=None):
            assert query == "ممكن تفاصيل المشروع؟"
            assert k == 4
            return [hit]

    monkeypatch.setattr(answer.llm, "chat", lambda _messages: {"content": "المشروع فيه وحدات وخدمات."})
    state = _state()
    result = answer.answer_node({"lead_state": state, "user_text": "ممكن تفاصيل المشروع؟"}, deps=SimpleNamespace(rag=Rag()))
    # contracts-v2.1: the source goes to ChatMessage.sources (chips), not into the text.
    assert [(s.title, s.url) for s in result["sources"]] == [("دليل المشروع", "https://example.test/guide")]
    assert "المصدر" not in result["reply_text"]
    assert result["lead_state"].failures.guard_rejections == 0


def test_answer_uses_safe_broker_offer_when_rag_has_no_hits():
    class Rag:
        def search(self, query, k=4, entity_id=None):
            return []

    state = _state()
    result = answer.answer_node({"lead_state": state, "user_text": "سؤال"}, deps=SimpleNamespace(rag=Rag()))
    assert "وسيط عقاري" in result["reply_text"]
