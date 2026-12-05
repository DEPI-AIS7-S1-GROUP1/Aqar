"""contracts-v2.1: store the source chips of an AI message

messages.sources holds ChatMessage.sources as JSON: a list of {"title", "url"}.
NULL = the message has no sources (every message written before this migration).

Revision ID: 0008
Revises: 0007
Create Date: 2026-12-05
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("messages", sa.Column("sources", JSONB, nullable=True))
    op.create_check_constraint(
        "ck_messages_sources_array", "messages",
        "sources IS NULL OR jsonb_typeof(sources) = 'array'",
    )


def downgrade() -> None:
    op.drop_constraint("ck_messages_sources_array", "messages", type_="check")
    op.drop_column("messages", "sources")
