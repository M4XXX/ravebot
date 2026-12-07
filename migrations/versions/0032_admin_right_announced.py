"""Admin rights: remember which new rights the admin log has already named.

Revision ID: 0032
Revises: 0031
Create Date: 2026-12-07
"""
from alembic import op

revision = "0032"
down_revision = "0031"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("CREATE TABLE admin_right_announced (right_key TEXT PRIMARY KEY)")


def downgrade() -> None:
    op.execute("DROP TABLE admin_right_announced")
