"""Text search inside paths and titles; a small replacement for the metadata index

* ``ix_items_rel_path_trgm`` / ``ix_items_title_trgm``: "contains" searches of the
  query language read the whole items table. They need the pg_trgm extension, which
  ships with Postgres (contrib) and which the database owner may create. Where it
  is not available the searches stay as they were.
* ``ix_items_metadata`` indexed every key and every value of every item, including
  document text. Only two questions used it; each gets its own partial index.

Built CONCURRENTLY: scans keep writing meanwhile.

Revision ID: c8f3a1d96b27
Revises: b5d20f7c8e16
Create Date: 2026-12-16
"""

from __future__ import annotations

import logging

from sqlalchemy import text

from alembic import op

revision = "c8f3a1d96b27"
down_revision = "b5d20f7c8e16"
branch_labels = None
depends_on = None

log = logging.getLogger("alembic.runtime.migration")

_SMALL = {
    "ix_items_extract_error": (
        "ON items (library_id, rel_path)"
        " WHERE status = 'active' AND metadata ? '_extract_error'"
    ),
    "ix_items_needs_chunks": (
        "ON items (id) WHERE status = 'active'"
        " AND (metadata ? 'body_text' OR metadata ? 'ocr_text') AND NOT metadata ? '_chunks_fp'"
    ),
}
_TRIGRAM = {
    "ix_items_rel_path_trgm": "ON items USING gin (rel_path gin_trgm_ops)",
    "ix_items_title_trgm": "ON items USING gin (title gin_trgm_ops) WHERE title IS NOT NULL",
}


def _build(indexes: dict[str, str]) -> None:
    for name, definition in indexes.items():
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


def _have_trigrams() -> bool:
    """Create pg_trgm if possible. Failing to is not a reason to stop an upgrade."""
    bind = op.get_bind()
    if bind.execute(text("SELECT 1 FROM pg_extension WHERE extname = 'pg_trgm'")).scalar():
        return True
    if not bind.execute(
        text("SELECT 1 FROM pg_available_extensions WHERE name = 'pg_trgm'")
    ).scalar():
        return False
    op.execute(
        """
        DO $$
        BEGIN
            CREATE EXTENSION IF NOT EXISTS pg_trgm;
        EXCEPTION WHEN insufficient_privilege THEN
            RAISE NOTICE 'not allowed to create pg_trgm';
        END $$;
        """
    )
    return bool(
        bind.execute(text("SELECT 1 FROM pg_extension WHERE extname = 'pg_trgm'")).scalar()
    )


def upgrade() -> None:
    with op.get_context().autocommit_block():
        _build(_SMALL)
        if _have_trigrams():
            _build(_TRIGRAM)
        else:
            log.warning("pg_trgm is not available: text searches in reports stay slow")
        op.execute("DROP INDEX CONCURRENTLY IF EXISTS ix_items_metadata")


def downgrade() -> None:
    with op.get_context().autocommit_block():
        _build({"ix_items_metadata": "ON items USING gin (metadata)"})
        # The extension stays: something else may have come to use it.
        for name in (*_SMALL, *_TRIGRAM):
            op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {name}")
