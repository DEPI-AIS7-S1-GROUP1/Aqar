"""The "explain" intent: "المقدم ده معناه إيه؟", "يعني إيه قسط؟", "يعني اي معناه اي".

Answered in code with fixed short definitions (no LLM, no RAG), then the pending
question is asked again in a different wording, so the conversation goes on.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from app.agent import phrases
from app.agent.nodes.ask import ask_streak, question_for, select_missing_slot
from app.contracts import LeadState, Slots


def explain_turn(state: Mapping[str, Any]) -> list[str]:
    """The terms this message asks about, or [] when it is not an explain question.

    A message that also gives a value ("معايا مليون مقدم، يعني ايه القسط؟") is not
    one: it goes through extraction so the value is kept.
    """
    from app.agent.nodes.extract import code_values

    text = str(state.get("user_text") or "")
    asked = state.get("asked_slot")
    terms = phrases.explain_terms(text, asked if isinstance(asked, str) else None)
    if terms and any(v is not None for name, v in code_values(text) if name != "intent"):
        return []
    return terms


def explain_node(state: Mapping[str, Any]) -> dict[str, Any]:
    """Definition + the pending (or next missing) question. Slots and score stay as they were."""
    terms = explain_turn(state) or phrases.named_terms(state.get("user_text"))
    lead_state = state.get("lead_state")
    slots = lead_state.slots if isinstance(lead_state, LeadState) else Slots()
    asked = state.get("asked_slot")
    slot = asked if isinstance(asked, str) and asked in phrases.ASK_TEMPLATES else None
    slot = slot or select_missing_slot(slots)
    parts = [phrases.explanation(terms)]
    updated = dict(state)
    if slot is not None:
        # The previous turn asked this slot: the next wording, never the same words.
        streak = ask_streak({**state, "asked_slot": asked}, slot) if slot == asked else 0
        parts.append(question_for(slot, streak, slots))
        updated["ask_streak"] = streak
        updated["quick_replies"] = list(phrases.QUICK_REPLIES.get(slot, ()))
    updated.update({
        "reply_text": "\n\n".join(p for p in parts if p),
        "card_listing_ids": [],
        "sources": None,
        "route": "explain",
        "ask_slot": slot,
    })
    return updated
