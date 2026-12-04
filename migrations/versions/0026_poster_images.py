"""The image kind of poster_assets.

Revision ID: 0026
Revises: 0025
Create Date: 2026-12-04

poster_assets.kind accepts image next to club_logo, qr and font. Images are added,
never replaced, so the single-row index poster_assets_single stays as it is. The
downgrade deletes the image rows before it restores the old check.
"""
from alembic import op

revision = "0026"
down_revision = "0025"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE poster_assets DROP CONSTRAINT poster_assets_kind_check")
    op.execute(
        """
        ALTER TABLE poster_assets ADD CONSTRAINT poster_assets_kind_check
            CHECK (kind IN ('club_logo', 'qr', 'font', 'image'))
        """
    )


def downgrade() -> None:
    op.execute("DELETE FROM poster_assets WHERE kind = 'image'")
    op.execute("ALTER TABLE poster_assets DROP CONSTRAINT poster_assets_kind_check")
    op.execute(
        """
        ALTER TABLE poster_assets ADD CONSTRAINT poster_assets_kind_check
            CHECK (kind IN ('club_logo', 'qr', 'font'))
        """
    )
