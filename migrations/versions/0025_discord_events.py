"""Discord scheduled events mirrored from the Notion Events rows.

Revision ID: 0025
Revises: 0024
Create Date: 2026-12-03

discord_events: one row per Notion event id that has (or is about to get) a
Discord scheduled event. state is claimed (row reserved, creation pending),
created or gone; digest is the hash of the last synced content.
"""
from alembic import op

revision = "0025"
down_revision = "0024"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE discord_events (
            event_id TEXT PRIMARY KEY,
            discord_event_id BIGINT,
            state TEXT NOT NULL DEFAULT 'claimed',
            digest TEXT NOT NULL DEFAULT '',
            poster_id INTEGER,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now()
        )
        """
    )


def downgrade() -> None:
    op.execute("DROP TABLE discord_events")
