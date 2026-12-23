"""saved_searches: alert on new files that match

Revision ID: d8a2f6c41b70
Revises: c5f9b3d08e24
Create Date: 2026-12-22
"""

from __future__ import annotations

from alembic import op

revision = "d8a2f6c41b70"
down_revision = "c5f9b3d08e24"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE saved_searches ADD COLUMN IF NOT EXISTS alert_params jsonb,"
        " ADD COLUMN IF NOT EXISTS alert_through timestamptz"
    )


def downgrade() -> None:
    op.execute(
        "ALTER TABLE saved_searches DROP COLUMN IF EXISTS alert_params,"
        " DROP COLUMN IF EXISTS alert_through"
    )
