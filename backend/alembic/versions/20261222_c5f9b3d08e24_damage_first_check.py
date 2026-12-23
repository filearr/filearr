"""damaged_files.first_check: found the first time the file was compared

Revision ID: c5f9b3d08e24
Revises: b4e8a2c97d13
Create Date: 2026-12-22
"""

from __future__ import annotations

from alembic import op

revision = "c5f9b3d08e24"
down_revision = "b4e8a2c97d13"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Reports from before this column stay as they are shown now (false).
    op.execute(
        "ALTER TABLE damaged_files"
        " ADD COLUMN IF NOT EXISTS first_check boolean NOT NULL DEFAULT false"
    )


def downgrade() -> None:
    op.execute("ALTER TABLE damaged_files DROP COLUMN IF EXISTS first_check")
