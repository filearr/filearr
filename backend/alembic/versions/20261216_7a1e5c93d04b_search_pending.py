"""search_pending: items whose search document is out of date

Every extracted or embedded file queued its own one-item sync job, and each held a
worker slot while it waited for Meilisearch. Items are now noted here and written
in batches.

Revision ID: 7a1e5c93d04b
Revises: 4d8b2f6e1c93
Create Date: 2026-12-16
"""

from __future__ import annotations

from alembic import op

revision = "7a1e5c93d04b"
down_revision = "4d8b2f6e1c93"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("CREATE SEQUENCE IF NOT EXISTS search_pending_seq")
    op.execute(
        "CREATE TABLE IF NOT EXISTS search_pending ("
        " item_id uuid PRIMARY KEY,"
        " seq bigint NOT NULL DEFAULT nextval('search_pending_seq'))"
    )
    op.execute("CREATE INDEX IF NOT EXISTS ix_search_pending_seq ON search_pending (seq)")


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS search_pending")
    op.execute("DROP SEQUENCE IF EXISTS search_pending_seq")
