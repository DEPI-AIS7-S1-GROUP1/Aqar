from types import SimpleNamespace

from app.agent.deps import get_deps
from app.agent.graph import RealAgent
from app.agent.nodes import ask, extract
from app.agent.nodes.handoff import CUSTOMER_HANDOFF_MESSAGE, build_lead_brief
from app.contracts import (
    AffordabilityResult,
    LeadBrief,
    LeadState,
    Mode,
    PaymentPlan,
    Slot,
)
from app.services.fakes import FakeFinance, FakeLeadStore, FakeListingRepo, FakeRag
from app.services.interfaces import AgentTurn


def test_run_turn_returns_agent_turn_with_fake_services(monkeypatch):
    get_deps.cache_clear()
    monkeypatch.setattr(
        extract,
        "chat",
        lambda *_args, **_kwargs: {
            "tool_calls": [{"name": extract.TOOL_NAME, "arguments": {"intent": "search"}}]
        },
    )
    monkeypatch.setattr(ask, "generate_question", lambda slot: ask._fallback_question(slot))

    turn = RealAgent().run_turn("conversation-test", "محتاج أدور على شقة")

    assert isinstance(turn, AgentTurn)
    assert turn.reply_text
    assert turn.mode == Mode.AI_ACTIVE
    assert isinstance(turn.lead_state, LeadState)
    assert turn.lead_state.conversation_id == "conversation-test"
    assert turn.card_listing_ids == []


def test_dependencies_are_cached():
    get_deps.cache_clear()

    first = get_deps()
    second = get_deps()

    assert first is second


def test_lead_brief_is_built_only_from_existing_state():
    from app.contracts import AffordabilityEntry, Score, Slots

    state = LeadState(
        conversation_id="conversation-brief",
        lead_id="lead-brief",
        slots=Slots(areas=Slot(value=["new_cairo"], confirmed=True)),
        shown_listing_ids=["NC-001"],
        affordability=[AffordabilityEntry(
            listing_id="NC-001", plan_id="plan-nc-001", status="fit"
        )],
        score=Score(value=80, band="hot", reasons=["confirmed area: +5"]),
    )
    brief = build_lead_brief({"lead_state": state, "card_listing_ids": ["NC-001"]})

    assert isinstance(brief, LeadBrief)
    assert brief.confirmed.areas == ["new_cairo"]
    assert brief.score == 80
    assert brief.matched_units[0].listing_id == "NC-001"
    # Rule-based summary from the same state (no LLM), see test_lead_brief_units_summary.
    assert brief.summary_text.startswith("العميل بيدور على وحدة في التجمع.")
    assert all("@" not in str(item) for item in brief.model_dump().values())


class _RecordingLeadStore(FakeLeadStore):
    def __init__(self):
        self.briefs = []
        self.states = []
        self.events = []

    def save_handoff(self, brief):
        self.briefs.append(brief)

    def upsert_from_state(self, state):
        self.states.append(state)

    def add_event(self, lead_id, delta, reason):
        self.events.append((lead_id, delta, reason))


class _Repo(FakeListingRepo):
    def plans_for(self, listing_id):
        if listing_id == "NC-001":
            return [PaymentPlan(plan_id="plan-nc-001", years=10, frequency="monthly")]
        return []


class _Finance(FakeFinance):
    def build_plan(self, listing, plan, annual_discount_rate_pct=None):
        return SimpleNamespace(listing_id=listing.listing_id, plan_id=plan.plan_id)

    def affordability(self, slots, plan):
        if not slots.budget_total_egp.confirmed:
            return AffordabilityResult(
                listing_id=plan.listing_id,
                plan_id=plan.plan_id,
                status="unknown",
                reason="budget confirmation is missing",
                missing_fields=["budget_total_egp"],
            )
        return AffordabilityResult(
            listing_id=plan.listing_id,
            plan_id=plan.plan_id,
            status="fit",
            reason="confirmed financial limits match the plan",
            down_payment_required_egp=1,
            down_payment_available_egp=1,
            down_payment_gap_egp=0,
            monthly_required_egp=1,
            monthly_capacity_egp=1,
            monthly_gap_egp=0,
        )


def test_end_to_end_scoring_handoff_interrupt_and_broker_resume(monkeypatch):
    get_deps.cache_clear()
    store = _RecordingLeadStore()
    deps = SimpleNamespace(repo=_Repo(), finance=_Finance(), rag=FakeRag(), lead_store=store)
    agent = RealAgent(deps=deps)
    ask_calls = []
    extraction_calls = []

    def fake_extract_chat(messages, tools=None, response_format=None):
        text = messages[-1]["content"]
        extraction_calls.append(text)
        if "التجمع" in text:
            fields = {"intent": "search", "areas": ["new_cairo"]}
        elif "المقدم" in text:
            fields = {"intent": "search"}
        elif "3 شهور" in text:
            fields = {"intent": "search", "timeline": "0-3m"}
        elif "ميزانيتي" in text:
            fields = {"intent": "search"}
        elif "احجز" in text:
            fields = {"intent": "visit_or_reserve"}
        else:
            fields = {"intent": "search"}
        return {"tool_calls": [{"name": extract.TOOL_NAME, "arguments": fields}]}

    monkeypatch.setattr(extract, "chat", fake_extract_chat)
    monkeypatch.setattr(ask, "generate_question", lambda slot: ask_calls.append(slot) or ask._fallback_question(slot))
    monkeypatch.setattr(
        "app.agent.nodes.respond.llm.chat",
        lambda _messages: {"content": "لقيتلك اختيار مناسب، تقدر تشوف تفاصيله في البطاقة."},
    )

    messages = [
        "بدور على شقة في التجمع",
        "أيوه كل البيانات اللي قلتها صح",
        "المقدم مليون ونص والقسط 30 ألف",
        "أيوه كل البيانات اللي قلتها صح",
        "بفكر أشتري خلال 3 شهور",
        "أيوه كل البيانات اللي قلتها صح",
        "ميزانيتي الإجمالية 3 مليون",
        "أيوه كل البيانات اللي قلتها صح",
        "تمام، شكرًا",
        "عايز احجز",
    ]
    observed_scores = []
    final_turn = None
    for message in messages:
        final_turn = agent.run_turn("conversation-e2e", message)
        observed_scores.append(final_turn.lead_state.score.value)

    # A value the customer states counts at once; the "أيوه ... صح" turns change nothing.
    assert observed_scores == [5, 5, 25, 25, 55, 55, 55, 80, 80, 100]
    assert final_turn is not None
    assert final_turn.mode == Mode.HANDOFF_PENDING
    assert final_turn.reply_text == CUSTOMER_HANDOFF_MESSAGE
    assert len(store.briefs) == 1
    brief = store.briefs[0]
    assert brief.trigger == "hot_visit_or_reserve"
    assert brief.score == 100
    assert brief.confirmed.down_payment_available_egp == 1_500_000
    assert brief.confirmed.monthly_capacity_egp == 30_000
    assert brief.matched_units
    assert store.states[-1].mode == Mode.HANDOFF_PENDING

    resumed = agent.resume_after_takeover("conversation-e2e", "broker-test")
    assert resumed.mode == Mode.HUMAN_ACTIVE
    assert resumed.reply_text == ""
    assert resumed.lead_state.score.value == 100
    assert resumed.lead_state.handoff.trigger == "hot_visit_or_reserve"

    call_count = len(extraction_calls)
    after_takeover = agent.run_turn("conversation-e2e", "ممكن تفاصيل الوحدة؟")
    assert after_takeover.mode == Mode.HUMAN_ACTIVE
    assert after_takeover.reply_text == ""
    assert after_takeover.lead_state.score.value == 100
    assert len(extraction_calls) == call_count
