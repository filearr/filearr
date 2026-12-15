"""items.content_hash and permission_snapshots.item_id indexes

Both columns are looked up constantly and had none: copy counts read the whole
items table for every page of search results, and every search-document write (and
every hard-deleted item, through ON DELETE SET NULL) read all permission snapshots.

Built CONCURRENTLY in an autocommit block, so scans keep writing meanwhile.

Revision ID: 4d8b2f6e1c93
Revises: 9c3f1e7a2b58
Create Date: 2026-12-15
"""

from __future__ import annotations

from alembic import op

revision = "4d8b2f6e1c93"
down_revision = "9c3f1e7a2b58"
branch_labels = None
depends_on = None

_INDEXES = {
    "ix_items_content_hash": "ON items (content_hash) WHERE content_hash IS NOT NULL",
    "ix_permission_snapshots_item_time": (
        "ON permission_snapshots (item_id, collected_at DESC, id DESC) WHERE item_id IS NOT NULL"
    ),
}


def upgrade() -> None:
    with op.get_context().autocommit_block():
        for name, definition in _INDEXES.items():
            # An interrupted CONCURRENTLY build leaves an INVALID index that
            # IF NOT EXISTS would keep forever; drop that one first.
            op.execute(
                f"""
                DO $$
                BEGIN
                    IF EXISTS (
                        SELECT 1 FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid
                        WHERE c.relname = '{name}' AND NOT i.indisvalid
                    ) THEN
                        EXECUTE 'DROP INDEX {name}';
                    END IF;
                END $$;
                """
            )
            op.execute(f"CREATE INDEX CONCURRENTLY IF NOT EXISTS {name} {definition}")


def downgrade() -> None:
    with op.get_context().autocommit_block():
        for name in _INDEXES:
            op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {name}")
