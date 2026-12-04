"""The Discord user name of a guest DJ.

Revision ID: 0028
Revises: 0027
Create Date: 2026-12-04

djs.discord_name holds the unique Discord account name (the @name, stored lowercase) of a
guest DJ whose member is not on the server yet. It is NULL for every other DJ. A name
belongs to at most one DJ (unique ignoring case; NULLs do not collide).
"""
from alembic import op

revision = "0028"
down_revision = "0027"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE djs ADD COLUMN discord_name TEXT NULL")
    op.execute("CREATE UNIQUE INDEX ux_djs_discord_name ON djs (lower(discord_name))")


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS ux_djs_discord_name")
    op.execute("ALTER TABLE djs DROP COLUMN discord_name")
