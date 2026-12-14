"""Replay the feedback-round-1 conversations and check each turn (no LLM here).

The cases live in ``data/feedback_round1.json``. The pytest suite runs them with a fake
LLM; ``scripts/eval_feedback.py`` runs them against the configured real provider and
prints pass/fail and seconds per turn.
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from app.agent import phrases
from app.contracts import LeadState

CASES_FILE = Path(__file__).parent / "data" / "feedback_round1.json"


def load_cases(path: Path = CASES_FILE) -> list[dict[str, Any]]:
    return json.loads(path.read_text(encoding="utf-8"))["cases"]


@dataclass
class TurnResult:
    case_id: str
    say: str
    seconds: float
    checked: bool
    problems: list[str] = field(default_factory=list)

    @property
    def passed(self) -> bool:
        return not self.problems


def _asked(reply: str) -> str | None:
    """Which slot's template the reply ends with (its last paragraph), if any."""
    last = reply.split("\n\n")[-1].strip()
    if last == phrases.AREA_TOO_BROAD:
        return "area"
    for slot, options in phrases.ASK_TEMPLATES.items():
        for option in options:
            head = option.split("{amount}")[-1] if "{amount}" in option else option
            if last.endswith(head):
                return slot
    return None


def check_turn(expect: dict[str, Any], turn: Any, previous_reply: str | None) -> list[str]:
    """Problems with one turn, in plain words; [] means it passed."""
    problems: list[str] = []
    reply = str(getattr(turn, "reply_text", "") or "")
    lead = getattr(turn, "lead_state", None)
    slots = lead.slots if isinstance(lead, LeadState) else None
    for name, value in (expect.get("slots") or {}).items():
        got = getattr(slots, name).value if slots else None
        if got != value:
            problems.append(f"{name}={got!r}, expected {value!r}")
    for name in expect.get("confirmed") or []:
        if not (slots and getattr(slots, name).confirmed):
            problems.append(f"{name} not confirmed")
    for name in expect.get("unset") or []:
        got = getattr(slots, name).value if slots else None
        if got is not None:
            problems.append(f"{name}={got!r}, expected unset")
    for text in expect.get("reply_contains") or []:
        if text not in reply:
            problems.append(f"reply lacks {text!r}")
    for text in expect.get("reply_not_contains") or []:
        if text in reply:
            problems.append(f"reply has {text!r}")
    if "ask" in expect and _asked(reply) != expect["ask"]:
        problems.append(f"asked {_asked(reply)!r}, expected the {expect['ask']!r} template")
    chips = list(getattr(turn, "quick_replies", None) or [])
    for chip in expect.get("chips_include") or []:
        if chip not in chips:
            problems.append(f"chip {chip!r} missing")
    if expect.get("new_wording") and previous_reply is not None and reply == previous_reply:
        problems.append("same words as the previous reply")
    if expect.get("cards") and not getattr(turn, "card_listing_ids", None):
        problems.append("no unit cards")
    if expect.get("no_sources") and getattr(turn, "sources", None):
        problems.append("reply has RAG sources")
    return problems


def run_case(agent: Any, case: dict[str, Any], conversation_id: str) -> list[TurnResult]:
    results: list[TurnResult] = []
    previous: str | None = None
    for spec in case["turns"]:
        start = time.perf_counter()
        turn = agent.run_turn(conversation_id, spec["say"])
        seconds = time.perf_counter() - start
        expect = spec.get("expect")
        problems = check_turn(expect, turn, previous) if expect else []
        results.append(TurnResult(case["id"], spec["say"], seconds, expect is not None, problems))
        previous = str(getattr(turn, "reply_text", "") or "")
    return results
