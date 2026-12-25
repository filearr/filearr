"""A table for the semantic-search vectors

Moves nothing: the worker does that afterwards, in short steps (filearr.vectors).

Revision ID: c4d9e6b13f82
Revises: b8f2d4a71c60
Create Date: 2026-12-27
"""

from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "c4d9e6b13f82"
down_revision = "b8f2d4a71c60"
branch_labels = None
depends_on = None

_NEW = "ix_items_active_id"
_OLD = "ix_items_needs_embedding"


def _build(name: str, definition: str) -> None:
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


def upgrade() -> None:
    op.create_table(
        "item_embeddings",
        sa.Column("item_id", postgresql.UUID(as_uuid=True),
                  sa.ForeignKey("items.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("fp", sa.Text(), nullable=False),
        sa.Column("text_hash", sa.Text(), nullable=True),
        sa.Column("vector", sa.LargeBinary(), nullable=False),
        if_not_exists=True,
    )
    # Such bytes do not compress; do not spend time on trying.
    op.execute("ALTER TABLE item_embeddings ALTER COLUMN vector SET STORAGE EXTERNAL")
    op.create_index("ix_item_embeddings_fp", "item_embeddings", ["fp", "item_id"],
                    if_not_exists=True)
    with op.get_context().autocommit_block():
        _build(_NEW, "ON items (id) WHERE status = 'active'")
        op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {_OLD}")


def downgrade() -> None:
    # The vectors are not put back: the older version makes them again.
    with op.get_context().autocommit_block():
        _build(_OLD, "ON items (id) WHERE status = 'active'"
                     " AND (metadata ->> '_embedding_fp') IS NULL")
        op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {_NEW}")
    op.drop_table("item_embeddings")
