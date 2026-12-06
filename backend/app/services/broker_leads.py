"""S2-M5-05 broker-side lead access: list, brief, and the guarded mode changes.

Appendix C has no read side for leads, so this module adds one small interface that
only the broker router uses. Same pattern as the other services: a Protocol, a fake,
a real class, and a switch (``USE_REAL_LEADS=1``).

State machine (who may move the conversation, and from where):

    takeover  AI_ACTIVE | HANDOFF_PENDING  ->  HUMAN_ACTIVE
    release   HUMAN_ACTIVE                 ->  AI_ACTIVE
    close     AI_ACTIVE | HANDOFF_PENDING | HUMAN_ACTIVE  ->  CLOSED
    message   only while HUMAN_ACTIVE (checked by the router)

Every change is a compare-and-set on the conversation ``version``. The version is
the same counter ``POST /conversations/{id}/messages`` reads before and after an AI
turn, so a takeover that lands during an AI turn makes that reply get dropped.
If two brokers click at the same time, exactly one wins and the other gets
``ModeConflict`` (HTTP 409).

Rules: unknown is None, never 0. Nothing here logs slots, briefs or message text.
"""

from __future__ import annotations

import re
import threading
from collections.abc import Iterable
from datetime import UTC, datetime
from typing import Annotated, Protocol

from fastapi import Depends
from sqlalchemy import bindparam, text
from sqlalchemy.orm import Session

from app.contracts import (
    Band,
    LeadBrief,
    LeadState,
    LeadSummary,
    MatchedUnit,
    Mode,
    Score,
    Slots,
)
from app.core.db import get_session
from app.core.switches import use_real

TAKEOVER_FROM = frozenset({Mode.AI_ACTIVE, Mode.HANDOFF_PENDING})
RELEASE_FROM = frozenset({Mode.HUMAN_ACTIVE})
CLOSE_FROM = frozenset({Mode.AI_ACTIVE, Mode.HANDOFF_PENDING, Mode.HUMAN_ACTIVE})
IN_PROGRESS = "in_progress"  # brief trigger before any handoff (frontend label exists)


class LeadNotFound(LookupError):
    """No lead with this id (or its conversation row is missing)."""


class ModeConflict(Exception):
    """The conversation is not in an allowed mode, or it changed while we worked."""

    def __init__(self, current: Mode) -> None:
        super().__init__(f"conversation is {current.value}")
        self.current = current


class BrokerLeadRepo(Protocol):
    def list_leads(self, band: Band | None = None) -> list[LeadSummary]:
        """All leads: waiting for a broker first, then highest score. ``band`` filters."""
        ...

    def get_summary(self, lead_id: str) -> LeadSummary | None: ...

    def get_brief(self, lead_id: str) -> LeadBrief | None:
        """Latest handoff brief, or None when the AI has not handed this lead over yet."""
        ...

    def current_brief(self, lead_id: str) -> LeadBrief | None:
        """A brief built from the lead as it is now (no handoff needed); None if no lead."""
        ...

    def transition(self, lead_id: str, allowed_from: Iterable[Mode], to: Mode,
                   broker_id: str) -> LeadSummary:
        """Move the conversation to ``to`` if it is in ``allowed_from``.

        Raises LeadNotFound or ModeConflict. Returns the updated summary.
        """
        ...


def _sorted(leads: list[LeadSummary]) -> list[LeadSummary]:
    # Customers waiting for a broker first; then highest score, newest message first.
    return sorted(leads, key=lambda s: (s.mode != Mode.HANDOFF_PENDING, -s.score,
                                        -s.last_message_at.timestamp()))


# --------------------------------------------------------------------------- fake


class FakeBrokerLeadRepo:
    """In-memory repo with synthetic leads (no names, no phones). Thread-safe."""

    def __init__(self, leads: list[LeadSummary] | None = None,
                 briefs: dict[str, LeadBrief] | None = None) -> None:
        self._lock = threading.Lock()
        self._leads: dict[str, LeadSummary] = {s.lead_id: s for s in (leads or [])}
        self._versions: dict[str, int] = {lead_id: 0 for lead_id in self._leads}
        self._briefs = dict(briefs or {})
        self.taken_by: dict[str, str] = {}

    @classmethod
    def seeded(cls) -> FakeBrokerLeadRepo:
        now = datetime.now(UTC)

        def lead(n: int, score: int, band: Band, mode: Mode, interest: str | None):
            return LeadSummary(lead_id=f"lead_demo{n}", conversation_id=f"conv_demo{n}",
                               score=score, band=band, mode=mode, main_interest=interest,
                               last_message_at=now)

        leads = [
            lead(1, 82, Band.HOT, Mode.HANDOFF_PENDING, "new_cairo, 3 bedrooms"),
            lead(2, 55, Band.WARM, Mode.AI_ACTIVE, "new_cairo"),
            lead(3, 18, Band.COLD, Mode.AI_ACTIVE, None),
        ]
        briefs = {
            "lead_demo1": LeadBrief(lead_id="lead_demo1", trigger="visit_requested",
                                    band=Band.HOT, score=82),
        }
        return cls(leads, briefs)

    def list_leads(self, band: Band | None = None) -> list[LeadSummary]:
        with self._lock:
            found = [s for s in self._leads.values() if band is None or s.band == band]
            return _sorted([s.model_copy() for s in found])

    def get_summary(self, lead_id: str) -> LeadSummary | None:
        with self._lock:
            found = self._leads.get(lead_id)
            return found.model_copy() if found else None

    def get_brief(self, lead_id: str) -> LeadBrief | None:
        with self._lock:
            return self._briefs.get(lead_id)

    def current_brief(self, lead_id: str) -> LeadBrief | None:
        with self._lock:
            found = self._leads.get(lead_id)
        if found is None:
            return None
        return brief_from_state(lead_id, found.score, found.band, Slots(), [], [])

    def has_lead(self, lead_id: str) -> bool:
        with self._lock:
            return lead_id in self._leads

    def transition(self, lead_id: str, allowed_from: Iterable[Mode], to: Mode,
                   broker_id: str) -> LeadSummary:
        allowed = set(allowed_from)
        with self._lock:
            current = self._leads.get(lead_id)
            if current is None:
                raise LeadNotFound(lead_id)
            if current.mode not in allowed:
                raise ModeConflict(current.mode)
            updated = current.model_copy(update={"mode": to})
            self._leads[lead_id] = updated
            self._versions[lead_id] += 1
            if to == Mode.HUMAN_ACTIVE:
                self.taken_by[lead_id] = broker_id
            return updated.model_copy()

    def version(self, lead_id: str) -> int:
        with self._lock:
            return self._versions[lead_id]


# --------------------------------------------------------------------------- real

# The customer's name comes from users; the phone from user_contacts, and only when
# contact_consent is true (contracts-v2.2). Neither is ever passed to the agent.
_SUMMARY_SQL = """
SELECT l.lead_id, l.conversation_id, l.score, l.band,
       COALESCE(c.mode, l.mode) AS mode,
       l.main_interest,
       COALESCE((SELECT max(m.created_at) FROM messages m
                 WHERE m.conversation_id = l.conversation_id), l.updated_at)
           AS last_message_at,
       u.name AS customer_name,
       CASE WHEN uc.contact_consent THEN uc.phone END AS customer_phone
FROM leads l
LEFT JOIN conversations c ON c.conversation_id = l.conversation_id
LEFT JOIN users u ON u.user_id = COALESCE(c.user_id, l.user_id)
LEFT JOIN user_contacts uc ON uc.user_id = u.user_id
"""


def _summary(row) -> LeadSummary:
    return LeadSummary(lead_id=row.lead_id, conversation_id=row.conversation_id,
                       score=row.score, band=Band(row.band), mode=Mode(row.mode),
                       main_interest=row.main_interest,
                       last_message_at=row.last_message_at,
                       customer_name=getattr(row, "customer_name", None),
                       customer_phone=getattr(row, "customer_phone", None))


def brief_from_state(lead_id: str, score: int, band: Band, slots: Slots,
                     reasons: list[str], shown_listing_ids: list[str]) -> LeadBrief:
    """A brief from the lead as it is now, for a lead the AI has not handed over yet.

    Same shape as the handoff brief (trigger ``in_progress``). The broker reads the
    messages from GET /conversations/{id}, which the lead page already loads.
    """
    from app.agent.nodes.handoff import build_lead_brief

    state = LeadState(conversation_id="", lead_id=lead_id, slots=slots,
                      score=Score(value=score, band=band, reasons=reasons),
                      shown_listing_ids=shown_listing_ids)
    brief = build_lead_brief({"lead_state": state})
    return brief.model_copy(update={"trigger": IN_PROGRESS})


_SCORE_EVENT = re.compile(r"^Score changed from -?\d+ to -?\d+: ")


def event_reasons(reason: str) -> list[str]:
    """The reason codes of a score event ("Score changed from 5 to 15: a: +5; b: +10").

    The latest event holds every factor of the current score, as codes the broker UI
    maps to Arabic ("confirmed area: +5" -> "العميل أكد المنطقة (+٥)").
    """
    body = _SCORE_EVENT.sub("", reason, count=1)
    if body == "no confirmed scoring factors":
        return []
    return [part.strip() for part in body.split("; ") if part.strip()]


def with_shown_units(brief: LeadBrief, shown_ids: list[str]) -> LeadBrief:
    """Add every card the customer was shown (saved with the messages) to a brief.

    The handoff brief only knew the units in the agent's state at handoff time (lost on a
    restart before checkpoints were persisted). Units it already has keep their plan and
    affordability; the others are added as "unknown". A missing summary is built here.
    """
    from app.agent.nodes.handoff import build_summary

    known = {unit.listing_id for unit in brief.matched_units}
    extra = [MatchedUnit(listing_id=i, affordability="unknown")
             for i in dict.fromkeys(shown_ids) if i and i not in known]
    units = [*brief.matched_units, *extra]
    summary = brief.summary_text
    if extra or summary is None:
        summary = build_summary(brief.confirmed, units, brief.trigger, brief.open_questions)
    return brief.model_copy(update={"matched_units": units, "summary_text": summary})


class RealBrokerLeadRepo:
    """Postgres repo over leads, handoffs and conversations (migrations 0002 and 0004)."""

    def __init__(self, db: Session) -> None:
        self.db = db

    def list_leads(self, band: Band | None = None) -> list[LeadSummary]:
        sql = _SUMMARY_SQL + (" WHERE l.band = :band" if band is not None else "")
        sql += (" ORDER BY (COALESCE(c.mode, l.mode) = 'HANDOFF_PENDING') DESC,"
                " l.score DESC, last_message_at DESC, l.lead_id")
        params = {"band": band.value} if band is not None else {}
        return [_summary(r) for r in self.db.execute(text(sql), params)]

    def get_summary(self, lead_id: str) -> LeadSummary | None:
        row = self.db.execute(text(_SUMMARY_SQL + " WHERE l.lead_id = :lead_id"),
                              {"lead_id": lead_id}).fetchone()
        return _summary(row) if row else None

    def _shown_ids(self, conversation_id: str) -> list[str]:
        """Every card listing id of every AI message, in order, without duplicates."""
        return list(dict.fromkeys(listing_id for r in self.db.execute(
            text("SELECT card_listing_ids FROM messages WHERE conversation_id = :cid "
                 "AND card_listing_ids IS NOT NULL ORDER BY created_at"),
            {"cid": conversation_id}) for listing_id in (r.card_listing_ids or [])))

    def get_brief(self, lead_id: str) -> LeadBrief | None:
        row = self.db.execute(
            text("SELECT h.brief, l.conversation_id FROM handoffs h "
                 "JOIN leads l ON l.lead_id = h.lead_id WHERE h.lead_id = :lead_id "
                 "ORDER BY h.at DESC, h.handoff_id DESC LIMIT 1"),
            {"lead_id": lead_id}).fetchone()
        if row is None:
            return None
        return with_shown_units(LeadBrief.model_validate(row.brief),
                                self._shown_ids(row.conversation_id))

    def current_brief(self, lead_id: str) -> LeadBrief | None:
        row = self.db.execute(
            text("SELECT lead_id, conversation_id, score, band, slots FROM leads "
                 "WHERE lead_id = :lead_id"), {"lead_id": lead_id}).fetchone()
        if row is None:
            return None
        latest = self.db.execute(
            text("SELECT reason FROM lead_events WHERE lead_id = :lead_id "
                 "ORDER BY at DESC, event_id DESC LIMIT 1"), {"lead_id": lead_id}).fetchone()
        reasons = event_reasons(latest.reason) if latest else []
        shown = self._shown_ids(row.conversation_id)
        slots = Slots.model_validate(row.slots) if isinstance(row.slots, dict) else Slots()
        return brief_from_state(row.lead_id, row.score, Band(row.band), slots,
                                list(dict.fromkeys(reasons)), shown)

    def transition(self, lead_id: str, allowed_from: Iterable[Mode], to: Mode,
                   broker_id: str) -> LeadSummary:
        allowed = [m.value for m in allowed_from]
        try:
            row = self.db.execute(
                text("SELECT l.conversation_id, c.mode, c.version "
                     "FROM leads l JOIN conversations c "
                     "ON c.conversation_id = l.conversation_id "
                     "WHERE l.lead_id = :lead_id"),
                {"lead_id": lead_id}).fetchone()
            if row is None:
                raise LeadNotFound(lead_id)
            if row.mode not in allowed:
                raise ModeConflict(Mode(row.mode))

            # Compare-and-set. A second request that read the same version matches
            # zero rows here (Postgres re-checks the WHERE after the first commit).
            stmt = text(
                "UPDATE conversations SET mode = :to, version = version + 1, "
                "updated_at = now() "
                "WHERE conversation_id = :cid AND version = :version "
                "AND mode IN :allowed"
            ).bindparams(bindparam("allowed", expanding=True))
            changed = self.db.execute(stmt, {"to": to.value, "cid": row.conversation_id,
                                             "version": row.version, "allowed": allowed})
            if changed.rowcount != 1:
                latest = self.db.execute(
                    text("SELECT mode FROM conversations WHERE conversation_id = :cid"),
                    {"cid": row.conversation_id}).fetchone()
                raise ModeConflict(Mode(latest.mode) if latest else Mode(row.mode))

            self.db.execute(
                text("UPDATE leads SET mode = :to, version = version + 1, "
                     "updated_at = now() WHERE lead_id = :lead_id"),
                {"to": to.value, "lead_id": lead_id})
            if to == Mode.HUMAN_ACTIVE:
                # taken_by is the broker's user id, never a name or a phone.
                self.db.execute(
                    text("UPDATE handoffs SET taken_by = :broker, taken_at = now() "
                         "WHERE taken_by IS NULL AND handoff_id = ("
                         "SELECT handoff_id FROM handoffs WHERE lead_id = :lead_id "
                         "ORDER BY at DESC, handoff_id DESC LIMIT 1)"),
                    {"broker": broker_id, "lead_id": lead_id})
            self.db.commit()
        except BaseException:
            self.db.rollback()
            raise
        summary = self.get_summary(lead_id)
        assert summary is not None
        return summary


# ------------------------------------------------------------------- dependency

_FAKE = FakeBrokerLeadRepo.seeded()


def get_broker_lead_repo(db: Annotated[Session, Depends(get_session)]) -> BrokerLeadRepo:
    """Real repo when USE_REAL_LEADS=1, otherwise the seeded in-memory fake."""
    if use_real("USE_REAL_LEADS"):
        return RealBrokerLeadRepo(db)
    return _FAKE
