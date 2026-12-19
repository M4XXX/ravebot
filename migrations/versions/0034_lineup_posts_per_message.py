"""DJ channel lineup posts: one row per message instead of one per channel.

Revision ID: 0034
Revises: 0033
Create Date: 2026-12-19

The bot keeps every lineup post it made, so the latest post of an event can be updated
later and old posts can be deleted. snapshot is the content the message shows ('' for a
post made before this revision: unknown).
"""
from alembic import op

revision = "0034"
down_revision = "0033"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE dj_channel_lineup_posts DROP CONSTRAINT dj_channel_lineup_posts_pkey"
    )
    op.execute("ALTER TABLE dj_channel_lineup_posts ADD PRIMARY KEY (message_id)")
    op.execute(
        "ALTER TABLE dj_channel_lineup_posts ADD COLUMN snapshot TEXT NOT NULL DEFAULT ''"
    )
    op.execute(
        "CREATE INDEX ix_dj_channel_lineup_posts_channel ON dj_channel_lineup_posts (channel_id)"
    )


def downgrade() -> None:
    op.execute("DROP INDEX ix_dj_channel_lineup_posts_channel")
    # Back to the last post per channel (message ids grow with time)
    op.execute(
        "DELETE FROM dj_channel_lineup_posts p USING dj_channel_lineup_posts newer "
        "WHERE newer.channel_id = p.channel_id AND newer.message_id > p.message_id"
    )
    op.execute("ALTER TABLE dj_channel_lineup_posts DROP COLUMN snapshot")
    op.execute(
        "ALTER TABLE dj_channel_lineup_posts DROP CONSTRAINT dj_channel_lineup_posts_pkey"
    )
    op.execute("ALTER TABLE dj_channel_lineup_posts ADD PRIMARY KEY (channel_id)")
