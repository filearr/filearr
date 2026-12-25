"""Removing missing files by hand, stored reports, kept report rows, arrivals

Revision ID: b8f2d4a71c60
Revises: a6c3e8f05d17
Create Date: 2026-12-26
"""

from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "b8f2d4a71c60"
down_revision = "a6c3e8f05d17"
branch_labels = None
depends_on = None

_INDEX = "ix_items_arrivals"
_UUID = postgresql.UUID(as_uuid=True)
_TIME = sa.DateTime(timezone=True)


def upgrade() -> None:
    with op.get_context().autocommit_block():
        # On its own: the lock it takes must not last as long as the update.
        op.execute("ALTER TABLE items ADD COLUMN IF NOT EXISTS missing_since timestamptz")
        # Nobody wrote down when they went; the last time they were there is the closest.
        op.execute(
            "UPDATE items SET missing_since = last_seen"
            " WHERE status = 'missing' AND missing_since IS NULL"
        )
    op.create_table(
        "removals",
        sa.Column("id", _UUID, server_default=sa.text("uuidv7()"), primary_key=True),
        sa.Column("library_id", _UUID, sa.ForeignKey("libraries.id", ondelete="CASCADE"),
                  nullable=False),
        sa.Column("folder", sa.Text(), nullable=False),
        sa.Column("files", sa.BigInteger(), nullable=False),
        sa.Column("bytes", sa.BigInteger(), nullable=False),
        sa.Column("removed_at", _TIME, nullable=False),
        sa.Column("removed_by", sa.Text(), nullable=True),
        sa.UniqueConstraint("library_id", "removed_at", name="uq_removals_time"),
        if_not_exists=True,
    )
    op.create_table(
        "report_runs",
        sa.Column("report_id", sa.Text(), primary_key=True),
        sa.Column("computed_at", _TIME, nullable=False),
        sa.Column("seconds", sa.Float(), nullable=False),
        if_not_exists=True,
    )
    op.create_table(
        "report_rows",
        sa.Column("report_id", sa.Text(),
                  sa.ForeignKey("report_runs.report_id", ondelete="CASCADE"), primary_key=True),
        sa.Column("n", sa.Integer(), primary_key=True),
        sa.Column("library_id", _UUID, sa.ForeignKey("libraries.id", ondelete="CASCADE"),
                  nullable=True),
        sa.Column("keep_key", sa.Text(), nullable=True),
        sa.Column("keep_mark", sa.Text(), nullable=True),
        sa.Column("row", postgresql.JSONB(), nullable=False),
        if_not_exists=True,
    )
    op.create_index("ix_report_rows_library_id", "report_rows", ["library_id"],
                    if_not_exists=True)
    op.create_table(
        "kept_rows",
        sa.Column("report_id", sa.Text(), primary_key=True),
        sa.Column("keep_key", sa.Text(), primary_key=True),
        sa.Column("keep_mark", sa.Text(), nullable=False),
        sa.Column("kept_at", _TIME, server_default=sa.text("now()"), nullable=False),
        sa.Column("kept_by", sa.Text(), nullable=True),
        if_not_exists=True,
    )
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
            f"CREATE INDEX CONCURRENTLY IF NOT EXISTS {_INDEX} ON items (library_id, id)"
            " WHERE status = 'active' AND sidecar_of IS NULL"
        )


def downgrade() -> None:
    with op.get_context().autocommit_block():
        op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {_INDEX}")
    for table in ("kept_rows", "report_rows", "report_runs", "removals"):
        op.drop_table(table)
    op.drop_column("items", "missing_since")
