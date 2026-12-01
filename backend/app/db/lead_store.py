"""S2-M5-04 RealLeadStore: the Postgres side of the LeadStore protocol (Appendix C).

Tables come from migration 0004 (leads, lead_events, handoffs).
Rules:
* Unknown is NULL, never 0. A lead is written from LeadState as it is; this module
  invents no score, band or slot value.
* Every event has a non-blank reason; every handoff has a non-blank trigger. Checked
  here (clear error) and again by a CHECK constraint in the database.
* Order of calls: ``upsert_from_state`` first. ``add_event`` and ``save_handoff`` on a
  lead that does not exist raise ``LookupError`` instead of creating an empty lead.
* Nothing is logged: slots and briefs belong to a customer.
"""

from __future__ import annotations

import os

from app.contracts import LeadBrief, LeadState, Slots


def build_main_interest(slots: Slots) -> str | None:
    """Short text for the broker list, from CONFIRMED slots only.

    Example: ``"new_cairo, 3 bedrooms"``. ``None`` when nothing is confirmed yet.
    """
    parts: list[str] = []
    if slots.areas.confirmed and slots.areas.value:
        parts.extend(area for area in slots.areas.value if area)
    if slots.unit_type.confirmed and slots.unit_type.value:
        parts.append(slots.unit_type.value)
    bedrooms = slots.bedrooms_min.value
    if slots.bedrooms_min.confirmed and bedrooms is not None:
        parts.append(f"{bedrooms} bedroom" if bedrooms == 1 else f"{bedrooms} bedrooms")
    return ", ".join(parts) or None


def _plain_url(url: str) -> str:
    """psycopg wants postgresql://; Alembic-style URLs may carry +psycopg."""
    if url.startswith("postgres://"):
        url = "postgresql://" + url[len("postgres://"):]
    return url.replace("postgresql+psycopg://", "postgresql://", 1)


def _require_text(name: str, value: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be a non-blank string")
    return value


_UPSERT_LEAD = """
INSERT INTO leads (lead_id, conversation_id, score, band, mode, slots, main_interest)
VALUES (%(lead_id)s, %(conversation_id)s, %(score)s, %(band)s, %(mode)s,
        %(slots)s, %(main_interest)s)
ON CONFLICT (lead_id) DO UPDATE SET
    score = EXCLUDED.score,
    band = EXCLUDED.band,
    mode = EXCLUDED.mode,
    slots = EXCLUDED.slots,
    main_interest = EXCLUDED.main_interest,
    version = leads.version + 1,
    updated_at = now()
WHERE leads.conversation_id = EXCLUDED.conversation_id
RETURNING version
"""


class RealLeadStore:
    """LeadStore backed by Postgres (DATABASE_URL). One short transaction per call."""

    def __init__(self, database_url: str | None = None) -> None:
        url = database_url or os.getenv("DATABASE_URL")
        if not url:
            raise RuntimeError("DATABASE_URL is not set")
        self.url = _plain_url(url)

    def _connect(self):
        import psycopg  # lazy: unit tests run without a database driver

        return psycopg.connect(self.url)

    def upsert_from_state(self, state: LeadState) -> None:
        """Insert the lead, or update score, band, mode, slots and main_interest."""
        _require_text("lead_id", state.lead_id)
        _require_text("conversation_id", state.conversation_id)
        from psycopg import errors
        from psycopg.types.json import Jsonb

        params = {
            "lead_id": state.lead_id,
            "conversation_id": state.conversation_id,
            "score": state.score.value,
            "band": state.score.band.value,
            "mode": state.mode.value,
            "slots": Jsonb(state.slots.model_dump(mode="json")),
            "main_interest": build_main_interest(state.slots),
        }
        try:
            with self._connect() as conn:
                row = conn.execute(_UPSERT_LEAD, params).fetchone()
        except errors.UniqueViolation as exc:
            raise ValueError(
                f"conversation {state.conversation_id!r} already has another lead"
            ) from exc
        if row is None:
            # ON CONFLICT matched the lead_id, but the WHERE refused the update.
            raise ValueError(
                f"lead {state.lead_id!r} belongs to another conversation"
            )

    def add_event(self, lead_id: str, delta: int, reason: str) -> None:
        """Record one score change. The reason is required."""
        _require_text("lead_id", lead_id)
        _require_text("reason", reason)
        if isinstance(delta, bool) or not isinstance(delta, int):
            raise TypeError("delta must be an int")
        from psycopg import errors

        try:
            with self._connect() as conn:
                conn.execute(
                    "INSERT INTO lead_events (lead_id, delta, reason) VALUES (%s, %s, %s)",
                    (lead_id, delta, reason.strip()),
                )
        except errors.ForeignKeyViolation as exc:
            raise LookupError(
                f"lead {lead_id!r} does not exist: call upsert_from_state first"
            ) from exc

    def save_handoff(self, brief: LeadBrief) -> None:
        """Store the brief the broker reads. taken_by / taken_at stay NULL."""
        _require_text("lead_id", brief.lead_id)
        _require_text("trigger", brief.trigger)
        from psycopg import errors
        from psycopg.types.json import Jsonb

        try:
            with self._connect() as conn:
                conn.execute(
                    "INSERT INTO handoffs (lead_id, trigger, brief) VALUES (%s, %s, %s)",
                    (brief.lead_id, brief.trigger.strip(), Jsonb(brief.model_dump(mode="json"))),
                )
        except errors.ForeignKeyViolation as exc:
            raise LookupError(
                f"lead {brief.lead_id!r} does not exist: call upsert_from_state first"
            ) from exc
