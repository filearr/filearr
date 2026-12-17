"""change_warnings and libraries.change_limit_pct

A scan that finds very many files changed at once leaves a warning.

Revision ID: e7c1a9d05b32
Revises: d2a6f4b18c53
Create Date: 2026-12-17
"""

from __future__ import annotations

from alembic import op

revision = "e7c1a9d05b32"
down_revision = "d2a6f4b18c53"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE libraries ADD COLUMN IF NOT EXISTS change_limit_pct integer")
    op.execute(
        "CREATE TABLE IF NOT EXISTS change_warnings ("
        " id uuid PRIMARY KEY DEFAULT uuidv7(),"
        " library_id uuid NOT NULL REFERENCES libraries(id) ON DELETE CASCADE,"
        " scan_run_id uuid REFERENCES scan_runs(id) ON DELETE SET NULL,"
        " severity text NOT NULL,"
        " facts jsonb NOT NULL,"
        " created_at timestamptz NOT NULL DEFAULT now(),"
        " updated_at timestamptz NOT NULL DEFAULT now(),"
        " checked_at timestamptz)"
    )
    op.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_change_warnings_open"
        " ON change_warnings (library_id) WHERE checked_at IS NULL"
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS change_warnings")
    op.execute("ALTER TABLE libraries DROP COLUMN IF EXISTS change_limit_pct")
