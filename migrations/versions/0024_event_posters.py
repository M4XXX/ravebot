"""Event poster tables and the poster columns of announcement_posts.

Revision ID: 0024
Revises: 0023
Create Date: 2026-11-29

poster_templates: the layout per guild. poster_assets: club logo, QR code and
uploaded fonts. poster_backgrounds: images found in the poster image channel.
posters: one row per rendered version of an event's poster; the two image columns
are emptied some days after the event, the row stays. poster_votes: one vote per
admin and version. announcement_posts remembers whether a post takes a poster and
which one it shows (no foreign key).
"""
from alembic import op

revision = "0024"
down_revision = "0023"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE poster_templates (
            guild_id BIGINT PRIMARY KEY,
            template TEXT NOT NULL,
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
        )
        """
    )
    op.execute(
        """
        CREATE TABLE poster_assets (
            id SERIAL PRIMARY KEY,
            guild_id BIGINT NOT NULL,
            kind TEXT NOT NULL CHECK (kind IN ('club_logo', 'qr', 'font')),
            name TEXT NOT NULL,
            data BYTEA NOT NULL
        )
        """
    )
    op.execute(
        """
        CREATE UNIQUE INDEX poster_assets_single
            ON poster_assets (guild_id, kind) WHERE kind IN ('club_logo', 'qr')
        """
    )
    op.execute(
        """
        CREATE TABLE poster_backgrounds (
            attachment_id BIGINT PRIMARY KEY,
            guild_id BIGINT NOT NULL,
            channel_id BIGINT NOT NULL,
            message_id BIGINT NOT NULL,
            posted_at TIMESTAMPTZ NOT NULL,
            state TEXT NOT NULL DEFAULT 'ok' CHECK (state IN ('ok', 'rejected', 'removed')),
            last_used_at TIMESTAMPTZ
        )
        """
    )
    op.execute(
        """
        CREATE TABLE posters (
            id SERIAL PRIMARY KEY,
            event_id TEXT NOT NULL,
            version INTEGER NOT NULL,
            digest TEXT NOT NULL,
            background_id BIGINT NOT NULL,
            background BYTEA,
            image BYTEA,
            review_channel_id BIGINT,
            review_message_id BIGINT,
            review_closed BOOLEAN NOT NULL DEFAULT false,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            UNIQUE (event_id, version)
        )
        """
    )
    op.execute(
        """
        CREATE TABLE poster_votes (
            poster_id INTEGER NOT NULL REFERENCES posters (id) ON DELETE CASCADE,
            admin_id BIGINT NOT NULL,
            vote TEXT NOT NULL CHECK (vote IN ('accept', 'block')),
            voted_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            PRIMARY KEY (poster_id, admin_id)
        )
        """
    )
    op.execute(
        """
        ALTER TABLE announcement_posts
            ADD COLUMN with_poster BOOLEAN NOT NULL DEFAULT false,
            ADD COLUMN poster_id INTEGER
        """
    )


def downgrade() -> None:
    op.execute(
        "ALTER TABLE announcement_posts DROP COLUMN with_poster, DROP COLUMN poster_id"
    )
    op.execute("DROP TABLE poster_votes")
    op.execute("DROP TABLE posters")
    op.execute("DROP TABLE poster_backgrounds")
    op.execute("DROP TABLE poster_assets")
    op.execute("DROP TABLE poster_templates")
