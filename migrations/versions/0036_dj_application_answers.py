"""DJ applications: the texts a member wrote in the application popup.

Revision ID: 0036
Revises: 0035
Create Date: 2026-12-22

answers is a JSON object (question key -> text), empty for an application without texts.
It is stored so a deleted review message can be posted again with the same texts.
"""
from alembic import op

revision = "0036"
down_revision = "0035"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE dj_applications ADD COLUMN answers JSONB NOT NULL DEFAULT '{}'")


def downgrade() -> None:
    op.execute("ALTER TABLE dj_applications DROP COLUMN answers")
