"""A complete, throwaway Filearr for the end-to-end tests: built console, API, worker,
a generated library that has been scanned, one agent.

Needs a Postgres 18 and a Meilisearch, and ``npm run build`` done:

    docker run -d -p 127.0.0.1:55433:5432 -e POSTGRES_PASSWORD=pw postgres:18
    docker run -d -p 127.0.0.1:57700:7700 -e MEILI_MASTER_KEY=e2e-master-key-0123 \
        getmeili/meilisearch:v1.53.1
    cd frontend && npm run build && npm run e2e

Playwright starts this script itself. The database and the index are recreated on
every start.
"""

from __future__ import annotations

import asyncio
import logging
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

PORT = int(os.environ.get("E2E_PORT", "8499"))
PG = os.environ.get("E2E_POSTGRES", "postgresql://postgres:pw@127.0.0.1:55433/postgres")
REPO = Path(__file__).resolve().parents[2]
DB = "filearr_e2e"

work = Path(tempfile.mkdtemp(prefix="filearr-e2e-"))
(work / "config").mkdir()
media = work / "media"
shutil.copytree(REPO / "frontend" / "dist", work / "static")
dsn = PG.rsplit("/", 1)[0] + "/" + DB
os.environ.update(
    FILEARR_DATABASE_URL=dsn.replace("postgresql://", "postgresql+psycopg://", 1),
    FILEARR_PROCRASTINATE_DSN=dsn,
    FILEARR_MEILI_URL=os.environ.get("E2E_MEILI", "http://127.0.0.1:57700"),
    FILEARR_MEILI_MASTER_KEY=os.environ.get("E2E_MEILI_KEY", "e2e-master-key-0123"),
    FILEARR_MEILI_INDEX="filearr_e2e",
    FILEARR_CONFIG_DIR=str(work / "config"),
    FILEARR_SECRET_KEY="e2e-secret-key-e2e-secret-key-e2e-secret",
    FILEARR_AUTH_ENABLED="true",
    FILEARR_AGENTS_ENABLED="true",
    FILEARR_SEMANTIC_ENABLED="false",
    FILEARR_UPDATE_CHECK_AUTO="false",
    # A busy machine must not postpone the sample library.
    FILEARR_EXTRACT_BACKPRESSURE_ENABLED="false",
    # Always warn, so that the page tests see the low-disk banner on any machine.
    FILEARR_DISK_WARN_FREE_GB="1000000",
)
sys.path.insert(0, str(REPO / "backend"))


def make_media() -> None:
    from PIL import Image

    (media / "Films" / "Example (2017)").mkdir(parents=True)
    (media / "Documents" / "Família & Amigos").mkdir(parents=True)
    (media / "Pictures").mkdir()
    (media / "Films" / "Example (2017)" / "Example (2017).mkv").write_bytes(b"\x1aE\xdf\xa3" * 500)
    (media / "Films" / "Example (2017)" / "Example (2017)-trailer.mkv").write_bytes(b"\x1aE" * 90)
    for n in range(12):
        Image.new("RGB", (640, 480), (20 * n, 90, 200 - 10 * n)).save(
            media / "Pictures" / f"photo-{n:02}.jpg"
        )
    shutil.copy(media / "Pictures" / "photo-00.jpg", media / "Documents" / "copy of photo.jpg")
    (media / "Documents" / "notes.md").write_text("# Notes\n\nquarterly report draft\n" * 20)
    (media / "Documents" / "Família & Amigos" / "ação #1 100%.txt").write_text("olá\n")
    (media / "Documents" / ("long-name-" * 18 + ".txt")).write_text("x")
    old = media / "Documents" / "no-date.csv"
    old.write_text("a,b\n1,2\n")
    os.utime(old, (0, 0))


async def seed() -> None:
    from datetime import UTC, datetime, timedelta

    from filearr import authx
    from filearr.db import SessionLocal, engine
    from filearr.models import Agent, Library, Principal, User
    from filearr.worker import proc_app
    from sqlalchemy import text

    async with SessionLocal() as s:
        for name, role in (("admin", "admin"), ("member", "user"), ("viewer", "viewer")):
            p = Principal(kind="user", global_role=role)
            s.add(p)
            await s.flush()
            s.add(
                User(
                    principal_id=p.id,
                    username=name,
                    password_hash=authx.hash_password("e2e-password-1"),
                    auth_provider="local",
                )
            )
        lib = Library(name="Sample", root_path=str(media))
        agent = Agent(
            name="workshop", hostname="workshop.lan", platform="windows",
            cert_fingerprint="E2E", last_seen_at=datetime.now(UTC) - timedelta(days=3),
        )
        s.add_all([lib, agent])
        await s.commit()
        lib_id = str(lib.id)

    async with proc_app.open_async():
        await proc_app.configure_task(
            "filearr.tasks.scan.scan_library", queue="scan"
        ).defer_async(library_id=lib_id)

    # The worker is already running; wait until the scan and all it leads to is done.
    for _ in range(240):
        async with SessionLocal() as s:
            scanned, left = (
                await s.execute(
                    text(
                        "SELECT (SELECT count(*) FROM scan_runs WHERE status = 'finished'), "
                        "(SELECT count(*) FROM procrastinate_jobs WHERE status IN "
                        "('todo', 'doing') AND queue_name IN "
                        "('scan', 'extract', 'thumbs', 'index'))"
                    )
                )
            ).one()
        if scanned and not left:
            break
        await asyncio.sleep(0.25)
    else:
        raise SystemExit(f"the sample library did not settle: {left} jobs left")
    await engine.dispose()


async def prepare_database() -> None:
    import psycopg

    async with await psycopg.AsyncConnection.connect(PG, autocommit=True) as c:
        await c.execute(f"DROP DATABASE IF EXISTS {DB} WITH (FORCE)")
        await c.execute(f"CREATE DATABASE {DB}")

    from filearr.search import client

    async with client() as c:
        await c.delete_index_if_exists("filearr_e2e")

    from scripts import init_db

    await init_db.main()
    await init_db.engine.dispose()


if __name__ == "__main__":
    logging.basicConfig(level=logging.WARNING)
    worker = None
    try:
        make_media()
        os.chdir(REPO / "backend")  # alembic.ini
        asyncio.run(prepare_database())
        worker = subprocess.Popen(
            [sys.executable, "-m", "procrastinate", "--app=filearr.worker.proc_app", "worker",
             "--concurrency", "4", "--queues", ""],
            env={**os.environ, "PYTHONPATH": str(REPO / "backend")},
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        asyncio.run(seed())
        os.chdir(work)  # the app serves ./static
        import uvicorn

        uvicorn.run("filearr.main:app", host="127.0.0.1", port=PORT, log_level="warning")
    finally:
        if worker is not None:
            worker.terminate()
            worker.wait(30)
        shutil.rmtree(work, ignore_errors=True)
