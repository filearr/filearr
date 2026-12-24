"""folder_copies: the Copied folders report; library_sizes: growth per library

Revision ID: f1a4d7b29c63
Revises: e3b7c9d52f86
Create Date: 2026-12-24
"""

from __future__ import annotations

from alembic import op

revision = "f1a4d7b29c63"
down_revision = "e3b7c9d52f86"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "CREATE TABLE IF NOT EXISTS folder_copies ("
        " library_id uuid NOT NULL REFERENCES libraries(id) ON DELETE CASCADE,"
        " folder text NOT NULL,"
        " files bigint NOT NULL,"
        " bytes bigint NOT NULL,"
        " not_compared bigint NOT NULL,"
        " read_in_full boolean NOT NULL,"
        " copy_library_id uuid REFERENCES libraries(id) ON DELETE SET NULL,"
        " copy_folder text,"
        " copy_files bigint,"
        " checked_at timestamptz NOT NULL,"
        " PRIMARY KEY (library_id, folder))"
    )
    op.execute(
        "CREATE TABLE IF NOT EXISTS library_sizes ("
        " library_id uuid NOT NULL REFERENCES libraries(id) ON DELETE CASCADE,"
        " day date NOT NULL,"
        " files bigint NOT NULL,"
        " bytes bigint NOT NULL,"
        " PRIMARY KEY (library_id, day))"
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS library_sizes")
    op.execute("DROP TABLE IF EXISTS folder_copies")
