"""RAG-grounded factual answers guarded against unsupported numbers and PII."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from app.agent import llm
from app.agent.deps import get_deps
from app.agent.nodes.guard import generate_guarded, numbers_in, sanitize_pii
from app.agent.normalize import normalize_text
from app.contracts import LeadState, SourceRef
from app.rag.search import sources_for

_UNAVAILABLE = "المعلومة دي مش متاحة عندي حاليًا. تحب أوصلك بوسيط عقاري يساعدك؟"

# Names (normalized, casefolded) that mean the customer asks about a developer, not an
# area. Developer profiles are indexed under the developer's own entity_id, so a search
# filtered by the customer's area would never return them.
_DEVELOPER_NAMES = tuple(
    (normalize_text(name) or "").casefold()
    for name in (
        "مطور", "المطور", "developer",
        "سوديك", "sodic",
        "بالم هيلز", "palm hills",
        "ماونتن فيو", "ماونتين فيو", "mountain view",
        "أوراسكوم", "orascom",
        "طلعت مصطفى", "tmg",
        "تطوير مصر", "tatweer",
        "هايد بارك", "hyde park",
        "سيتي إيدج", "سيتي ايدج", "city edge",
    )
)


def _area_entity(lead_state: LeadState | None) -> str | None:
    if lead_state is None:
        return None
    slot = lead_state.slots.areas
    if slot.confirmed and slot.value:
        return slot.value[0]
    return None


def _mentions_developer(question: str) -> bool:
    text = (normalize_text(question) or "").casefold()
    return any(name and name in text for name in _DEVELOPER_NAMES)


def _titled(hits: Any) -> list[Any]:
    return [
        hit for hit in (hits or [])
        if (getattr(hit, "source_title", None) or getattr(hit, "title", None) or getattr(hit, "heading", None))
    ]


def _search(rag: Any, question: str, lead_state: LeadState) -> list[Any]:
    """Area-filtered search first; unfiltered when that finds nothing or a developer is named."""
    area = _area_entity(lead_state)
    if area is not None and not _mentions_developer(question):
        hits = _titled(rag.search(question, k=4, entity_id=area))
        if hits:
            return hits
    return _titled(rag.search(question, k=4, entity_id=None))


def _source_refs(hits: list[Any]) -> list[SourceRef]:
    refs: list[SourceRef] = []
    for item in sources_for([h for h in hits if getattr(h, "source_url", None)]):
        refs.append(SourceRef(title=item["title"], url=item["url"]))
    return refs


def answer_node(state: Mapping[str, Any], *, deps: Any | None = None) -> dict[str, Any]:
    """Answer from retrieved passages, attach their sources, and guard the final text."""
    updated = dict(state)
    updated["sources"] = None
    lead_state = state.get("lead_state")
    if not isinstance(lead_state, LeadState):
        return updated
    services = deps if deps is not None else get_deps()
    question = sanitize_pii(str(state.get("user_text", state.get("text", ""))))
    titled_hits = _search(services.rag, question, lead_state)
    scores = [s for s in (getattr(h, "score", None) for h in titled_hits) if isinstance(s, (int, float))]
    # Read by the respond node, which writes the one "answer:" log line of the turn.
    updated["answer_stats"] = {"hits": len(titled_hits),
                               "top_score": max(scores) if scores else None, "guard": "pass"}
    if not titled_hits:
        updated["reply_text"] = _UNAVAILABLE
        return updated
    sources = _source_refs(titled_hits)

    source_titles = list(dict.fromkeys(
        str(getattr(hit, "source_title", None) or getattr(hit, "title", None) or hit.heading)
        for hit in titled_hits
    ))
    passages = "\n\n".join(
        f"المصدر: {title}\nالنص المسترجع: {sanitize_pii(str(hit.text))}"
        for hit, title in zip(titled_hits, [
            str(getattr(hit, "source_title", None) or getattr(hit, "title", None) or hit.heading)
            for hit in titled_hits
        ], strict=True)
    )
    prompt = (
        "أجب بالمصري بإيجاز اعتمادًا حصريًا على النصوص المسترجعة أدناه. "
        "ممنوع إضافة حقائق أو سياسات من خارجها. لا تكتب أي رقم إلا لو مكتوب حرفيًا في النصوص، "
        "ولا تكتب أسعارًا أو مبالغ من عندك؛ لو الإجابة تحتاج رقمًا مش موجود فقل إن التفاصيل غير متاحة. "
        "لا تذكر بيانات تواصل.\n\n"
        f"سؤال العميل: {question}\n\nالنصوص:\n{passages}"
    )

    def generate(retry: bool) -> str:
        messages = [
            {"role": "system", "content": "اكتب إجابة قصيرة من الأدلة فقط. أخرج نص الإجابة فقط."},
            {"role": "user", "content": prompt + (
                "\n\nإعادة المحاولة: احذف كل الأرقام تمامًا؛ لا تستخدم أرقامًا أو أرقامًا هندية."
                if retry else ""
            )},
        ]
        response = llm.chat(messages)
        content = response.get("content") if isinstance(response, Mapping) else None
        if sources:
            # The chat shows the sources as chips (ChatMessage.sources), not in the text.
            return content or ""
        return f"{content or ''}\nالمصدر: {'، '.join(source_titles)}"

    # Numbers written in the retrieved passages are sourced (shown as chips), so the
    # answer may repeat them; any other number is still rejected.
    passage_numbers = numbers_in(passages)

    def resolve(text: str) -> tuple[str, list[Any], bool]:
        return text, list(passage_numbers), True

    reasons: list[str] = []
    answer, updated_lead_state, used_fallback = generate_guarded(
        generate, lead_state, resolve=resolve, where="answer", reasons=reasons)
    if used_fallback:
        updated["answer_stats"]["guard"] = f"blocked:{reasons[-1] if reasons else 'rejected'}"
    # The respond node checks the reply again: the same passage numbers stay authorized
    # there, or it would block what this node just accepted (the Sodic bug).
    updated["authorized_numbers"] = [str(n) for n in passage_numbers]
    updated["reply_text"] = answer
    updated["lead_state"] = updated_lead_state
    updated["guard_fallback"] = used_fallback
    # The safe fallback is not written from the hits, so it gets no chips.
    updated["sources"] = sources if sources and not used_fallback else None
    return updated
