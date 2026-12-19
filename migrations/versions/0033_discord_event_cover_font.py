"""Discord events: the font the current cover was drawn with.

Revision ID: 0033
Revises: 0032
Create Date: 2026-12-19

NULL for an event without a cover, and for a cover drawn before this revision (always
with the default font).
"""
from alembic import op

revision = "0033"
down_revision = "0032"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE discord_events ADD COLUMN cover_font TEXT")


def downgrade() -> None:
    op.execute("ALTER TABLE discord_events DROP COLUMN cover_font")
