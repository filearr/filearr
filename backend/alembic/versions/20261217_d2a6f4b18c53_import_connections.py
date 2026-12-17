"""import_connections and pending_scans

Sonarr, Radarr and Lidarr can report an import; the folder is scanned shortly after.

Revision ID: d2a6f4b18c53
Revises: c8f3a1d96b27
Create Date: 2026-12-17
"""

from __future__ import annotations

from alembic import op

revision = "d2a6f4b18c53"
down_revision = "c8f3a1d96b27"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "CREATE TABLE IF NOT EXISTS import_connections ("
        " id uuid PRIMARY KEY DEFAULT uuidv7(),"
        " name text NOT NULL UNIQUE,"
        " key_prefix text NOT NULL,"
        " key_hash text NOT NULL,"
        " enabled boolean NOT NULL DEFAULT true,"
        " mappings jsonb NOT NULL DEFAULT '[]',"
        " unmatched jsonb NOT NULL DEFAULT '[]',"
        " last_event text,"
        " last_event_at timestamptz,"
        " app text,"
        " created_at timestamptz NOT NULL DEFAULT now())"
    )
    op.execute(
        "CREATE TABLE IF NOT EXISTS pending_scans ("
        " library_id uuid NOT NULL REFERENCES libraries(id) ON DELETE CASCADE,"
        " rel_path text NOT NULL,"
        " due_at timestamptz NOT NULL,"
        " awaiting text,"
        " tries integer NOT NULL DEFAULT 0,"
        " gone boolean NOT NULL DEFAULT false,"
        " PRIMARY KEY (library_id, rel_path))"
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS pending_scans")
    op.execute("DROP TABLE IF EXISTS import_connections")
