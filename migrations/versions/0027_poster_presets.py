"""Custom poster presets and the preset a template is based on.

Revision ID: 0027
Revises: 0026
Create Date: 2026-12-04

poster_presets holds the guild's own presets (name and template JSON, names unique per guild
ignoring case). poster_templates remembers the preset its template was based on in
preset_ref and preset_name; both stay outside the template JSON.
"""
from alembic import op

revision = "0027"
down_revision = "0026"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE poster_presets (
            id SERIAL PRIMARY KEY,
            guild_id BIGINT NOT NULL,
            name TEXT NOT NULL,
            template TEXT NOT NULL,
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
        )
        """
    )
    op.execute(
        "CREATE UNIQUE INDEX poster_presets_name ON poster_presets (guild_id, lower(name))"
    )
    op.execute("ALTER TABLE poster_templates ADD COLUMN preset_ref TEXT NOT NULL DEFAULT ''")
    op.execute("ALTER TABLE poster_templates ADD COLUMN preset_name TEXT NOT NULL DEFAULT ''")


def downgrade() -> None:
    op.execute("ALTER TABLE poster_templates DROP COLUMN preset_name")
    op.execute("ALTER TABLE poster_templates DROP COLUMN preset_ref")
    op.execute("DROP TABLE poster_presets")
