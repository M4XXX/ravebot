"""Event names: which events have their own name, and the title drawn on a cover.

Revision ID: 0035
Revises: 0034
Create Date: 2026-12-19

- events.name_by_hand: the event has its own name, so a new default name never
  overwrites it. Existing events count as such unless they carry the built-in name.
- discord_events.cover_title: the title on the current cover picture. NULL for no cover
  and for a cover drawn before this revision (it shows the event ID with its date).
"""
from alembic import op

revision = "0035"
down_revision = "0034"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE events ADD COLUMN name_by_hand BOOLEAN NOT NULL DEFAULT false")
    op.execute(
        "UPDATE events SET name_by_hand = true"
        r" WHERE regexp_replace(event_id, '^\d{4}-\d{2}-\d{2}\s+', '') <> 'Rave Night'"
    )
    op.execute("ALTER TABLE discord_events ADD COLUMN cover_title TEXT")


def downgrade() -> None:
    op.execute("ALTER TABLE discord_events DROP COLUMN cover_title")
    op.execute("ALTER TABLE events DROP COLUMN name_by_hand")
