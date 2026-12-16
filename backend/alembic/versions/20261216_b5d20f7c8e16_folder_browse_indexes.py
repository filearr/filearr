"""Indexes for browsing folders: files per folder, and subfolder names

See filearr/folders.py for how they are used. Both are partial, so trashed items
and sidecars cost nothing. Built CONCURRENTLY: scans keep writing meanwhile.

Revision ID: b5d20f7c8e16
Revises: 7a1e5c93d04b
Create Date: 2026-12-16
"""

from __future__ import annotations

from alembic import op

revision = "b5d20f7c8e16"
down_revision = "7a1e5c93d04b"
branch_labels = None
depends_on = None

_BROWSABLE = "WHERE status <> 'trashed' AND sidecar_of IS NULL"
_INDEXES = {
    "ix_items_browse_path": f"ON items (library_id, rel_path text_pattern_ops) {_BROWSABLE}",
    "ix_items_folder_files": (
        "ON items (library_id, regexp_replace(rel_path, '[^/]*$', ''), filename) " + _BROWSABLE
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
