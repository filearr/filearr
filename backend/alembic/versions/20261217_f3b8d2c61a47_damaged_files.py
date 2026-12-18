"""damaged_files and libraries.verify_files

Files whose contents changed while their size and date did not.

Revision ID: f3b8d2c61a47
Revises: e7c1a9d05b32
Create Date: 2026-12-17
"""

from __future__ import annotations

from alembic import op

revision = "f3b8d2c61a47"
down_revision = "e7c1a9d05b32"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE libraries ADD COLUMN IF NOT EXISTS verify_files boolean NOT NULL DEFAULT false"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_items_verify_order"
        " ON items (library_id, last_verified_at, id)"
    )
    op.execute(
        "CREATE TABLE IF NOT EXISTS damaged_files ("
        " id uuid PRIMARY KEY DEFAULT uuidv7(),"
        " item_id uuid NOT NULL REFERENCES items(id) ON DELETE CASCADE,"
        " library_id uuid NOT NULL REFERENCES libraries(id) ON DELETE CASCADE,"
        " rel_path text NOT NULL,"
        " stored_hash text NOT NULL,"
        " found_hash text NOT NULL,"
        " size bigint NOT NULL,"
        " mtime timestamptz NOT NULL,"
        " alerted_at timestamptz,"
        " found_at timestamptz NOT NULL DEFAULT now(),"
        " checked_at timestamptz,"
        " checked_by text)"
    )
    op.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_damaged_files_open"
        " ON damaged_files (item_id) WHERE checked_at IS NULL"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_damaged_files_library ON damaged_files (library_id)"
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS damaged_files")
    op.execute("DROP INDEX IF EXISTS ix_items_verify_order")
    op.execute("ALTER TABLE libraries DROP COLUMN IF EXISTS verify_files")
