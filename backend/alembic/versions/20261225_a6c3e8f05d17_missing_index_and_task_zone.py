"""Index of missing files for Browse, and the time zone of a maintenance time

Revision ID: a6c3e8f05d17
Revises: f1a4d7b29c63
Create Date: 2026-12-25
"""

from __future__ import annotations

from alembic import op

revision = "a6c3e8f05d17"
down_revision = "f1a4d7b29c63"
branch_labels = None
depends_on = None

_INDEX = "ix_items_missing_path"


def upgrade() -> None:
    op.execute("ALTER TABLE maintenance_schedules ADD COLUMN IF NOT EXISTS timezone text")
    with op.get_context().autocommit_block():
        # An interrupted CONCURRENTLY build leaves an INVALID index that
        # IF NOT EXISTS would keep forever; drop that one first.
        op.execute(
            f"""
            DO $$
            BEGIN
                IF EXISTS (
                    SELECT 1 FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid
                    WHERE c.relname = '{_INDEX}' AND NOT i.indisvalid
                ) THEN
                    EXECUTE 'DROP INDEX {_INDEX}';
                END IF;
            END $$;
            """
        )
        op.execute(
            f"CREATE INDEX CONCURRENTLY IF NOT EXISTS {_INDEX}"
            " ON items (library_id, rel_path text_pattern_ops)"
            " WHERE status = 'missing' AND sidecar_of IS NULL"
        )


def downgrade() -> None:
    with op.get_context().autocommit_block():
        op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {_INDEX}")
    op.drop_column("maintenance_schedules", "timezone")
