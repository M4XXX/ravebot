"""DJ applications: one row per application, at most one active per member.

Revision ID: 0030
Revises: 0029
Create Date: 2026-12-05

status is open, approved, declined or closed. A member has at most one open or declined row
per guild; approved and closed rows stay as history.
"""
from alembic import op

revision = "0030"
down_revision = "0029"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "CREATE TABLE dj_applications ("
        "id BIGSERIAL PRIMARY KEY, "
        "guild_id BIGINT NOT NULL, "
        "user_id BIGINT NOT NULL, "
        "status TEXT NOT NULL CHECK (status IN ('open', 'approved', 'declined', 'closed')), "
        "review_channel_id BIGINT, "
        "review_message_id BIGINT, "
        "decided_by BIGINT, "
        "created_at TIMESTAMPTZ NOT NULL DEFAULT now(), "
        "updated_at TIMESTAMPTZ NOT NULL DEFAULT now())"
    )
    op.execute(
        "CREATE UNIQUE INDEX dj_applications_active ON dj_applications (guild_id, user_id) "
        "WHERE status IN ('open', 'declined')"
    )
    op.execute("CREATE INDEX dj_applications_message ON dj_applications (review_message_id)")


def downgrade() -> None:
    op.execute("DROP TABLE dj_applications")
