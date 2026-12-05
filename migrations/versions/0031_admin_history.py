"""Admin history: one row per change an admin or the owner made.

Revision ID: 0031
Revises: 0030
Create Date: 2026-12-05

actor_kind is admin or owner. old_value and new_value are optional short texts, count is the
number of items a bulk change touched. Rows older than the retention period are deleted.
"""
from alembic import op

revision = "0031"
down_revision = "0030"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "CREATE TABLE admin_history ("
        "id BIGSERIAL PRIMARY KEY, "
        "at TIMESTAMPTZ NOT NULL DEFAULT now(), "
        "guild_id BIGINT NOT NULL, "
        "actor_kind TEXT NOT NULL CHECK (actor_kind IN ('admin', 'owner')), "
        "actor_id BIGINT, "
        "actor_name TEXT NOT NULL, "
        "area TEXT NOT NULL, "
        "action TEXT NOT NULL, "
        "summary TEXT NOT NULL, "
        "old_value TEXT, "
        "new_value TEXT, "
        "count INTEGER)"
    )
    op.execute("CREATE INDEX admin_history_at ON admin_history (at)")


def downgrade() -> None:
    op.execute("DROP TABLE admin_history")
