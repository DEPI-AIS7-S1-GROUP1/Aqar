"""RAG-grounded factual answers guarded against unsupported numbers and PII."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from app.agent import llm
from app.agent.deps import get_deps
from app.agent.nodes.guard import generate_guarded, sanitize_pii
from app.contracts import LeadState

_UNAVAILABLE = "المعلومة دي مش متاحة عندي حاليًا. تحب أوصلك بوسيط عقاري يساعدك؟"


def _area_entity(lead_state: LeadState | None) -> str | None:
    if lead_state is None:
        return None
    slot = lead_state.slots.areas
    if slot.confirmed and slot.value:
        return slot.value[0]
    return None


def answer_node(state: Mapping[str, Any], *, deps: Any | None = None) -> dict[str, Any]:
    """Answer from retrieved passages, cite their titles, and guard the final text."""
    updated = dict(state)
    lead_state = state.get("lead_state")
    if not isinstance(lead_state, LeadState):
        return updated
    services = deps if deps is not None else get_deps()
    question = sanitize_pii(str(state.get("user_text", state.get("text", ""))))
    hits = services.rag.search(question, k=4, entity_id=_area_entity(lead_state))
    titled_hits = [
        hit for hit in (hits or [])
        if (getattr(hit, "source_title", None) or getattr(hit, "title", None) or getattr(hit, "heading", None))
    ]
    if not titled_hits:
        updated["reply_text"] = _UNAVAILABLE
        return updated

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
        "ممنوع إضافة حقائق أو سياسات من خارجها. لا تكتب أي أرقام أو مبالغ؛ "
        "لو الإجابة تحتاج رقمًا فقل إن التفاصيل غير متاحة. لا تذكر بيانات تواصل.\n\n"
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
        return f"{content or ''}\nالمصدر: {'، '.join(source_titles)}"

    answer, updated_lead_state, _used_fallback = generate_guarded(generate, lead_state)
    updated["reply_text"] = answer
    updated["lead_state"] = updated_lead_state
    return updated
