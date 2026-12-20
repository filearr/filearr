"""items: partial index of the files still to be embedded

The job that looks for them runs every 10 minutes and read the metadata of every item
(104 s on a catalog of 1.6M files) to find none. Built CONCURRENTLY: scans keep writing.

Revision ID: b4e8a2c97d13
Revises: a9d4e7b15c08
Create Date: 2026-12-19
"""

from __future__ import annotations

from alembic import op

revision = "b4e8a2c97d13"
down_revision = "a9d4e7b15c08"
branch_labels = None
depends_on = None

_NAME = "ix_items_needs_embedding"


def upgrade() -> None:
    with op.get_context().autocommit_block():
        # An interrupted CONCURRENTLY build leaves an INVALID index that
        # IF NOT EXISTS would keep forever; drop that one first.
        op.execute(
            f"""
            DO $$
            BEGIN
                IF EXISTS (
                    SELECT 1 FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid
                    WHERE c.relname = '{_NAME}' AND NOT i.indisvalid
                ) THEN
                    EXECUTE 'DROP INDEX {_NAME}';
                END IF;
            END $$;
            """
        )
        op.execute(
            f"CREATE INDEX CONCURRENTLY IF NOT EXISTS {_NAME} ON items (id)"
            " WHERE status = 'active' AND (metadata ->> '_embedding_fp') IS NULL"
        )


def downgrade() -> None:
    with op.get_context().autocommit_block():
        op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {_NAME}")
