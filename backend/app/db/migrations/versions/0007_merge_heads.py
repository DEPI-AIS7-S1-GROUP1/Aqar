"""Merge the four Sprint 2 heads into one

0002 (users/conversations), 0004 (leads/events/handoffs), 0005 (rag_chunks, after 0003)
and 0006 (nullable listing fields) all branch from 0001. They touch different tables or
different columns, so the merge needs no schema change.

Revision ID: 0007
Revises: 0002, 0004, 0005, 0006
Create Date: 2026-12-05
"""

revision = "0007"
down_revision = ("0002", "0004", "0005", "0006")
branch_labels = None
depends_on = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
