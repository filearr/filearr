"""file_checks: when a file was last read, out of items

Revision ID: a9d4e7b15c08
Revises: f3b8d2c61a47
Create Date: 2026-12-18
"""

from __future__ import annotations

from alembic import op

revision = "a9d4e7b15c08"
down_revision = "f3b8d2c61a47"
branch_labels = None
depends_on = None

# Agent files keep their date in items (written by filearr.verify). The old dates of
# central files stay there too, unused: clearing them rewrote 1.5M rows in minutes.
_CENTRAL = (
    "i.last_verified_at IS NOT NULL AND EXISTS ("
    "SELECT 1 FROM libraries l WHERE l.id = i.library_id AND l.source_agent_id IS NULL)"
)


def upgrade() -> None:
    op.execute("DROP INDEX IF EXISTS ix_items_verify_order")
    op.execute(
        "CREATE TABLE IF NOT EXISTS file_checks ("
        " item_id uuid PRIMARY KEY REFERENCES items(id) ON DELETE CASCADE,"
        " checked_at timestamptz NOT NULL)"
    )
    op.execute(
        "INSERT INTO file_checks (item_id, checked_at)"
        f" SELECT i.id, i.last_verified_at FROM items i WHERE {_CENTRAL}"
        " ON CONFLICT DO NOTHING"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_file_checks_order ON file_checks (checked_at, item_id)"
    )


def downgrade() -> None:
    # Dates written since the upgrade are lost; those files are only read sooner.
    op.execute("DROP TABLE IF EXISTS file_checks")
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_items_verify_order"
        " ON items (library_id, last_verified_at, id)"
    )
