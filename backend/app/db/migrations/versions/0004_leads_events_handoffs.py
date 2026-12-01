"""S2-M5-04 leads, lead_events, handoffs and listing_views

Where the agent writes scores, events and handoffs, and where the broker dashboard
reads them. Columns follow ``LeadState`` and ``LeadBrief`` in app/contracts.py.
Rules:
* Unknown is NULL, never 0. No numeric column has a server default.
* conversation_id and user_id are plain text with an index. No foreign key to
  another owner's table until Member 3 runs ``alembic merge heads`` (Sprint 2 plan).
* Foreign keys only between the tables of this migration (all owned by Member 5).
* Every lead event and every handoff has a non-blank reason / trigger (CHECK).
* The contract puts no bounds on the score, so the database adds none either.
* ``down_revision = "0001"``: the sprint rule says new migrations start from 0001
  (the PDF writes it as "0001_listings_developers_payment_plans", but the revision
  ID in that file is "0001"). Until the merge there is more than one head, so use
  ``alembic upgrade heads`` (or ``upgrade 0004``) instead of ``upgrade head``.

Revision ID: 0004
Revises: 0001
Create Date: 2026-12-01
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0004"
down_revision = "0001"   # sprint rule: new migrations start from 0001
branch_labels = None
depends_on = None

NOW = sa.text("now()")
TS = sa.DateTime(timezone=True)


def upgrade() -> None:
    op.create_table(
        "leads",
        sa.Column("lead_id", sa.Text, primary_key=True),
        # One lead per conversation. The unique constraint also gives the index.
        sa.Column("conversation_id", sa.Text, nullable=False, unique=True),
        # LeadState has no user_id: NULL until the conversation store fills it.
        sa.Column("user_id", sa.Text, nullable=True),
        sa.Column("score", sa.Integer, nullable=False),
        sa.Column("band", sa.Text, nullable=False),
        sa.Column("mode", sa.Text, nullable=False),
        # Slots.model_dump(mode="json"): each slot keeps its value (null = unknown)
        # and its confirmed flag.
        sa.Column("slots", JSONB, nullable=False),
        # Built from confirmed slots only, e.g. "new_cairo, 3 bedrooms". NULL = none yet.
        sa.Column("main_interest", sa.Text, nullable=True),
        # Bumped by every upsert, so a reader can tell a lead changed.
        sa.Column("version", sa.Integer, nullable=False, server_default=sa.text("1")),
        sa.Column("created_at", TS, nullable=False, server_default=NOW),
        sa.Column("updated_at", TS, nullable=False, server_default=NOW),
        sa.CheckConstraint("band IN ('cold', 'warm', 'hot')", name="ck_leads_band"),
        sa.CheckConstraint(
            "mode IN ('AI_ACTIVE', 'HANDOFF_PENDING', 'HUMAN_ACTIVE', 'CLOSED')",
            name="ck_leads_mode",
        ),
        sa.CheckConstraint("jsonb_typeof(slots) = 'object'", name="ck_leads_slots_object"),
        sa.CheckConstraint("version >= 1", name="ck_leads_version"),
    )
    op.create_index("ix_leads_user_id", "leads", ["user_id"])
    # The broker list sorts by score inside a band.
    op.create_index("ix_leads_band_score", "leads", ["band", "score"])

    op.create_table(
        "lead_events",
        sa.Column("event_id", sa.BigInteger, sa.Identity(), primary_key=True),
        sa.Column("lead_id", sa.Text,
                  sa.ForeignKey("leads.lead_id", ondelete="CASCADE"), nullable=False),
        sa.Column("delta", sa.Integer, nullable=False),
        sa.Column("reason", sa.Text, nullable=False),
        sa.Column("at", TS, nullable=False, server_default=NOW),
        sa.CheckConstraint("length(btrim(reason)) > 0", name="ck_lead_events_reason"),
    )
    op.create_index("ix_lead_events_lead_id_at", "lead_events", ["lead_id", "at"])

    op.create_table(
        "handoffs",
        sa.Column("handoff_id", sa.BigInteger, sa.Identity(), primary_key=True),
        sa.Column("lead_id", sa.Text,
                  sa.ForeignKey("leads.lead_id", ondelete="CASCADE"), nullable=False),
        sa.Column("trigger", sa.Text, nullable=False),
        sa.Column("brief", JSONB, nullable=False),          # LeadBrief.model_dump(mode="json")
        sa.Column("at", TS, nullable=False, server_default=NOW),
        # Set by the broker takeover (S2-M5-05). NULL = nobody took it yet.
        sa.Column("taken_by", sa.Text, nullable=True),
        sa.Column("taken_at", TS, nullable=True),
        sa.CheckConstraint("length(btrim(trigger)) > 0", name="ck_handoffs_trigger"),
        sa.CheckConstraint("jsonb_typeof(brief) = 'object'", name="ck_handoffs_brief_object"),
        sa.CheckConstraint("(taken_by IS NULL) = (taken_at IS NULL)",
                           name="ck_handoffs_taken_together"),
    )
    op.create_index("ix_handoffs_lead_id_at", "handoffs", ["lead_id", "at"])

    op.create_table(
        "listing_views",
        sa.Column("view_id", sa.BigInteger, sa.Identity(), primary_key=True),
        # Plain text: listings belong to Member 3, no cross-owner FK before the merge.
        sa.Column("listing_id", sa.Text, nullable=False),
        sa.Column("user_id", sa.Text, nullable=True),          # NULL = not signed in
        sa.Column("at", TS, nullable=False, server_default=NOW),
    )
    op.create_index("ix_listing_views_listing_id", "listing_views", ["listing_id"])
    op.create_index("ix_listing_views_user_id", "listing_views", ["user_id"])


def downgrade() -> None:
    op.drop_index("ix_listing_views_user_id", table_name="listing_views")
    op.drop_index("ix_listing_views_listing_id", table_name="listing_views")
    op.drop_table("listing_views")
    op.drop_index("ix_handoffs_lead_id_at", table_name="handoffs")
    op.drop_table("handoffs")
    op.drop_index("ix_lead_events_lead_id_at", table_name="lead_events")
    op.drop_table("lead_events")
    op.drop_index("ix_leads_band_score", table_name="leads")
    op.drop_index("ix_leads_user_id", table_name="leads")
    op.drop_table("leads")
