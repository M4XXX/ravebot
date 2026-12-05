"""Per-admin command rights: the default set and the custom sets.

Revision ID: 0029
Revises: 0028
Create Date: 2026-12-05

admin_right_defaults holds one allowed/denied flag per right key; admin_rights holds the custom
set of one admin (removed together with the admin). The keys below are a literal copy of the
registry at the time of this migration; every right starts allowed.
"""
from alembic import op

revision = "0029"
down_revision = "0028"
branch_labels = None
depends_on = None

_DEFAULTS = """
INSERT INTO admin_right_defaults (right_key, allowed) VALUES
    ('setup', TRUE),
    ('config show', TRUE),
    ('schedule show', TRUE),
    ('schedule default', TRUE),
    ('schedule apply', TRUE),
    ('schedule rule add', TRUE),
    ('schedule rule edit', TRUE),
    ('schedule rule remove', TRUE),
    ('create event', TRUE),
    ('edit event', TRUE),
    ('cancel event', TRUE),
    ('post lineup update', TRUE),
    ('button:lineup-info', TRUE),
    ('button:log-reply', TRUE),
    ('book dj slot', TRUE),
    ('cancel dj slot', TRUE),
    ('automatic dj booking', TRUE),
    ('list all djs', TRUE),
    ('dj add', TRUE),
    ('dj edit', TRUE),
    ('dj remove', TRUE),
    ('poster show', TRUE),
    ('poster enable', TRUE),
    ('poster disable', TRUE),
    ('poster channel', TRUE),
    ('button:poster-review', TRUE),
    ('announcements show', TRUE),
    ('announcements channel', TRUE),
    ('announcements general', TRUE),
    ('announcements start', TRUE),
    ('announcements publish', TRUE),
    ('announcements poster', TRUE),
    ('announcements rule add', TRUE),
    ('announcements rule edit', TRUE),
    ('announcements rule remove', TRUE)
"""


def upgrade() -> None:
    op.execute(
        "CREATE TABLE admin_right_defaults ("
        "right_key TEXT PRIMARY KEY, "
        "allowed BOOLEAN NOT NULL)"
    )
    op.execute(
        "CREATE TABLE admin_rights ("
        "discord_user_id BIGINT NOT NULL REFERENCES web_admins(discord_user_id) "
        "ON DELETE CASCADE, "
        "right_key TEXT NOT NULL, "
        "allowed BOOLEAN NOT NULL, "
        "PRIMARY KEY (discord_user_id, right_key))"
    )
    op.execute(_DEFAULTS)


def downgrade() -> None:
    op.execute("DROP TABLE admin_rights")
    op.execute("DROP TABLE admin_right_defaults")
