"""contracts-v2.1 source chips and the area-filter fallback of the answer node."""

from types import SimpleNamespace

from app.agent.deps import AgentDeps
from app.agent.graph import RealAgent
from app.agent.nodes import answer, ask, extract
from app.agent.nodes.guard import SAFE_FALLBACK
from app.contracts import LeadState, Slot, Slots, SourceRef
from app.rag.models import RagHit
from app.services.fakes import FakeFinance, FakeLeadStore, FakeListingRepo

SODIC = RagHit(
    text="سوديك مطور عقاري مقيد في البورصة.", doc_id="dev-sodic",
    source_url="https://example.test/sodic", score=0.8,
    doc_type="developer_profile", entity_id="sodic", title="سوديك (SODIC)",
    source_title="سوديك (SODIC)",
)
NEW_CAIRO = RagHit(
    text="التجمع فيه مدارس وجامعات.", doc_id="area-new-cairo",
    source_url="https://example.test/new-cairo", score=0.7,
    doc_type="area_guide", entity_id="new_cairo", title="دليل التجمع",
    source_title="دليل التجمع",
)


class RecordingRag:
    """Returns hits by entity filter and records every call."""

    def __init__(self, by_entity):
        self.by_entity = by_entity
        self.calls: list[str | None] = []

    def search(self, query, k=4, entity_id=None):
        self.calls.append(entity_id)
        return list(self.by_entity.get(entity_id, []))


def _state_with_area(area="new_cairo"):
    return LeadState(
        conversation_id="conv-src", lead_id="lead-src",
        slots=Slots(areas=Slot(value=[area], confirmed=True)),
    )


def _run(rag, text, monkeypatch, content="كلام عام من المصدر."):
    monkeypatch.setattr(answer.llm, "chat", lambda _messages: {"content": content})
    return answer.answer_node(
        {"lead_state": _state_with_area(), "user_text": text},
        deps=SimpleNamespace(rag=rag),
    )


# ------------------------------------------------------------- task 6: sources

def test_sources_come_from_the_hits_and_the_text_has_no_source_line(monkeypatch):
    rag = RecordingRag({"new_cairo": [NEW_CAIRO, NEW_CAIRO]})
    result = _run(rag, "التجمع فيه مدارس؟", monkeypatch)

    assert result["sources"] == [SourceRef(title="دليل التجمع", url="https://example.test/new-cairo")]
    assert result["reply_text"] == "كلام عام من المصدر."
    assert "المصدر:" not in result["reply_text"]


def test_no_hits_means_no_sources(monkeypatch):
    result = _run(RecordingRag({}), "سؤال", monkeypatch)
    assert result["sources"] is None
    assert "وسيط عقاري" in result["reply_text"]


def test_guard_fallback_gets_no_sources(monkeypatch):
    # An invented number is rejected twice, so the safe fallback is used.
    rag = RecordingRag({"new_cairo": [NEW_CAIRO]})
    result = _run(rag, "التجمع فيه مدارس؟", monkeypatch, content="فيه 37 مدرسة")
    assert result["reply_text"] == SAFE_FALLBACK
    assert result["sources"] is None


def test_hits_without_url_keep_the_old_source_line(monkeypatch):
    hit = SimpleNamespace(text="نص", title="دليل بدون رابط", source_title=None,
                          heading="", source_url="")
    rag = RecordingRag({"new_cairo": [hit]})
    result = _run(rag, "سؤال عن التجمع", monkeypatch)
    assert result["sources"] is None
    assert "المصدر: دليل بدون رابط" in result["reply_text"]


def test_real_agent_turn_carries_sources_and_next_turn_clears_them(monkeypatch):
    intent = {"value": "info"}
    monkeypatch.setattr(
        extract, "chat",
        lambda *_a, **_k: {"tool_calls": [{"name": extract.TOOL_NAME,
                                            "arguments": {"intent": intent["value"]}}]},
    )
    monkeypatch.setattr(ask, "generate_question", lambda slot: ask._fallback_question(slot))
    monkeypatch.setattr(answer.llm, "chat", lambda _messages: {"content": "سوديك مطور معروف."})
    deps = AgentDeps(repo=FakeListingRepo(), finance=FakeFinance(),
                     rag=RecordingRag({None: [SODIC]}), lead_store=FakeLeadStore())
    agent = RealAgent(deps)

    turn = agent.run_turn("conv-graph-src", "سوديك كويسة؟")
    assert turn.sources == [SourceRef(title="سوديك (SODIC)", url="https://example.test/sodic")]
    assert "المصدر" not in turn.reply_text

    intent["value"] = "search"
    second = agent.run_turn("conv-graph-src", "عايز شقة")
    assert second.sources is None


# --------------------------------------------------- task 7: area filter fallback

def test_developer_question_is_not_filtered_by_the_customer_area(monkeypatch):
    # Customer confirmed new_cairo, then asks about a developer.
    rag = RecordingRag({"new_cairo": [NEW_CAIRO], None: [SODIC]})
    result = _run(rag, "سوديك كويسة؟", monkeypatch)

    assert rag.calls == [None]
    assert result["sources"][0].url == "https://example.test/sodic"


def test_english_developer_name_is_detected(monkeypatch):
    rag = RecordingRag({"new_cairo": [NEW_CAIRO], None: [SODIC]})
    _run(rag, "Is SODIC a good developer?", monkeypatch)
    assert rag.calls == [None]


def test_empty_area_search_falls_back_to_unfiltered(monkeypatch):
    rag = RecordingRag({"new_cairo": [], None: [SODIC]})
    result = _run(rag, "الشركة دي ليها مشاريع فين؟", monkeypatch)

    assert rag.calls == ["new_cairo", None]
    assert result["sources"][0].url == "https://example.test/sodic"


def test_useful_area_search_is_used_alone(monkeypatch):
    rag = RecordingRag({"new_cairo": [NEW_CAIRO], None: [SODIC]})
    result = _run(rag, "التجمع فيه مدارس؟", monkeypatch)

    assert rag.calls == ["new_cairo"]
    assert result["sources"][0].url == "https://example.test/new-cairo"
