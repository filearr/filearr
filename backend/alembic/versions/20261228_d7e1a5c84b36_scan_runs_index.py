"""Index scan runs by library; drop an index the unique constraint already covers

Revision ID: d7e1a5c84b36
Revises: c4d9e6b13f82
Create Date: 2026-12-28
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "d7e1a5c84b36"
down_revision = "c4d9e6b13f82"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Both tables are small enough to do this in place.
    op.create_index("ix_scan_runs_library_started", "scan_runs",
                    ["library_id", sa.text("started_at DESC")], if_not_exists=True)
    # uq_thumbnail_manifest_item_tier starts with item_id as well.
    op.drop_index("ix_thumbnail_manifest_item", table_name="thumbnail_manifest", if_exists=True)


def downgrade() -> None:
    op.create_index("ix_thumbnail_manifest_item", "thumbnail_manifest", ["item_id"],
                    if_not_exists=True)
    op.drop_index("ix_scan_runs_library_started", table_name="scan_runs", if_exists=True)
