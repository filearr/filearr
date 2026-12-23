"""image_prints: what each photo looks like, for the Similar photos report

Revision ID: e3b7c9d52f86
Revises: d8a2f6c41b70
Create Date: 2026-12-22
"""

from __future__ import annotations

from alembic import op

revision = "e3b7c9d52f86"
down_revision = "d8a2f6c41b70"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "CREATE TABLE IF NOT EXISTS image_prints ("
        " item_id uuid PRIMARY KEY REFERENCES items(id) ON DELETE CASCADE,"
        " cache_key text NOT NULL,"
        " across bigint,"
        " down bigint,"
        " group_number bigint)"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_image_prints_group ON image_prints (group_number)"
        " WHERE group_number IS NOT NULL"
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS image_prints")
