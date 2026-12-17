"""Import connections: Sonarr, Radarr, Lidarr or any other tool reports a new file, we
scan its folder.

Two surfaces:

* ``/import-hooks/{id}``: called BY the app. Opened by the connection's own key and by
  nothing else; all it can cause is a scan of a folder inside a library.
* ``/import-connections``: admin management.

See ``filearr.import_hooks`` for the messages and ``filearr.tasks.pending_scans`` for what
happens to a noted folder.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import hashlib
import hmac
import json
import logging
import uuid
from datetime import UTC, datetime
from urllib.parse import parse_qs

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from filearr import audit
from filearr.db import get_session
from filearr.import_hooks import clean_path, find_place, guess_mapping, read_message
from filearr.models import ImportConnection, Library
from filearr.security import generate_key, require_scope
from filearr.tasks.pending_scans import note_folders, schedule

log = logging.getLogger("filearr.import_hooks")
router = APIRouter()
hook_router = APIRouter()

#: A season pack's message is some 100 KB.
MAX_BODY = 4 * 1024 * 1024
MAX_UNMATCHED = 20
_GUESS_SECONDS = 5.0


# --------------------------------------------------------------------------- #
# Called by the app                                                            #
# --------------------------------------------------------------------------- #
def _presented_key(request: Request) -> str | None:
    """The key from Basic auth (its password; what every version of the apps can
    send), a Bearer token or ``X-Api-Key``."""
    scheme, _, value = request.headers.get("authorization", "").partition(" ")
    if scheme.lower() == "basic":
        try:
            return base64.b64decode(value, validate=True).decode().partition(":")[2]
        except (binascii.Error, UnicodeDecodeError):
            return None
    if scheme.lower() == "bearer":
        return value.strip()
    return request.headers.get("x-api-key")


def _read_form(raw: bytes) -> dict | None:
    try:
        fields = parse_qs(raw.decode(), errors="strict", max_num_fields=1000)
    except ValueError:
        return None
    return {"path": fields.get("path"), "deleted": fields.get("deleted", [""])[0]}


async def _read_body(request: Request) -> dict:
    size = 0
    chunks = []
    async for chunk in request.stream():
        size += len(chunk)
        if size > MAX_BODY:
            raise HTTPException(413, "message too large")
        chunks.append(chunk)
    raw = b"".join(chunks)
    try:
        body = json.loads(raw)
    except (ValueError, RecursionError) as exc:
        # ``curl --data-urlencode path=...``: the easiest way to send any file name.
        # JSON is tried first, as curl calls everything a form unless told otherwise.
        kind = request.headers.get("content-type", "").partition(";")[0].strip().lower()
        form = _read_form(raw) if kind == "application/x-www-form-urlencoded" else None
        if form is None:
            raise HTTPException(422, "the message is not JSON") from exc
        return form
    if not isinstance(body, dict):
        raise HTTPException(422, "the message is not a JSON object")
    return body


async def _libraries(session: AsyncSession) -> list[Library]:
    """Those central scans itself."""
    return list(
        (
            await session.execute(select(Library).where(Library.source_agent_id.is_(None)))
        ).scalars()
    )


async def _guess(path: str, libraries: list[Library]) -> dict | None:
    roots = [(str(lib.id), lib.root_path) for lib in libraries]

    def look() -> dict | None:
        above = path.rpartition("/")[0]  # a request may name a file
        return guess_mapping(path, roots) or (guess_mapping(above, roots) if above else None)

    try:
        return await asyncio.wait_for(asyncio.to_thread(look), _GUESS_SECONDS)
    except TimeoutError:  # a share that does not answer; only the suggestion is lost
        return None


async def _note(
    session: AsyncSession,
    connection: ImportConnection,
    libraries: list[Library],
    wanted: list[dict],
) -> tuple[int, list[dict]]:
    """Put the folders of ``wanted`` (``{path, file, gone}``) on the scan list. Returns
    how many fit a library, and the ones that did not."""
    by_library: dict[str, dict[str, str | None]] = {}
    gone: set[str] = set()
    left = []
    for entry in wanted:
        place = find_place(entry["path"], connection.mappings, libraries)
        if place is None:
            left.append(entry)
            continue
        awaiting = None
        if entry.get("file"):
            file_place = find_place(entry["file"], connection.mappings, libraries)
            if file_place and file_place.library_id == place.library_id:
                awaiting = file_place.rel_path
        by_library.setdefault(place.library_id, {})[place.rel_path] = awaiting
        if entry.get("gone"):
            gone.add(place.library_id)
    for library_id, folders in by_library.items():
        await note_folders(session, uuid.UUID(library_id), folders, gone=library_id in gone)
    return sum(len(f) for f in by_library.values()), left


@hook_router.api_route("/{connection_id}", methods=["POST", "PUT"])
async def receive(
    connection_id: uuid.UUID,
    request: Request,
    session: AsyncSession = Depends(get_session),
) -> dict:
    """A message from the app, or ``{"path": ...}`` from any other tool. Answers
    200 for every message it understands, also for one that needs no scan: the apps
    switch a connection off after failures."""
    key = _presented_key(request)
    connection = await session.get(ImportConnection, connection_id)
    given = hashlib.sha256((key or "").encode()).hexdigest()
    if not hmac.compare_digest(given, connection.key_hash if connection else "0" * 64):
        raise HTTPException(401, "Unknown connection or wrong key")
    if not connection.enabled:
        raise HTTPException(403, "This connection is switched off in Filearr")
    try:
        message = read_message(await _read_body(request))
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc

    # Locked: two messages at once must not overwrite each other's unmatched folders.
    await session.refresh(connection, with_for_update=True)
    connection.last_event = message.event or "unknown"
    connection.last_event_at = datetime.now(UTC)
    connection.app = message.app or connection.app
    libraries = await _libraries(session)
    wanted = [
        {"path": path, "file": file, "gone": message.gone}
        for path, file in message.folders.items()
    ]
    queued, left = await _note(session, connection, libraries, wanted)
    if left:
        known = {u["path"] for u in left}
        stamp = connection.last_event_at.isoformat()
        # One guess per message: its folders share their beginning.
        suggestion = await _guess(left[0]["path"], libraries)
        fresh = [
            {
                **u,
                "at": stamp,
                "suggestion": suggestion
                if suggestion and find_place(u["path"], [suggestion], libraries)
                else None,
            }
            for u in left
        ]
        connection.unmatched = (
            fresh + [u for u in connection.unmatched if u["path"] not in known]
        )[:MAX_UNMATCHED]
        log.info("import connection %s: %d folder(s) fit no library", connection.name, len(left))
    await session.commit()
    if queued:
        await schedule()
    return {"event": message.event, "folders": queued, "unmatched": len(left)}


# --------------------------------------------------------------------------- #
# Management                                                                   #
# --------------------------------------------------------------------------- #
class Mapping(BaseModel):
    #: The folder as the app calls it, e.g. ``/tv`` or ``D:\\Media\\TV``.
    path: str = Field(min_length=1, max_length=4096)
    library_id: uuid.UUID
    #: Where in the library that folder is; empty = its root.
    folder: str = Field(default="", max_length=4096)

    @field_validator("path")
    @classmethod
    def _absolute(cls, v: str) -> str:
        path = clean_path(v)
        if path is None:
            raise ValueError("enter the full path, as the app shows it")
        return path

    @field_validator("folder")
    @classmethod
    def _inside(cls, v: str) -> str:
        parts = [p for p in v.replace("\\", "/").split("/") if p]
        if any(p in (".", "..") for p in parts) or "\x00" in v:
            raise ValueError("enter a folder inside the library")
        return "/".join(parts)


class ConnectionIn(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    mappings: list[Mapping] = Field(default_factory=list, max_length=50)

    @field_validator("name")
    @classmethod
    def _trimmed(cls, v: str) -> str:
        if not v.strip():
            raise ValueError("enter a name")
        return v.strip()


class ConnectionPatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=100)
    enabled: bool | None = None
    mappings: list[Mapping] | None = Field(default=None, max_length=50)


class UnmatchedOut(BaseModel):
    path: str
    at: datetime
    suggestion: Mapping | None


class ConnectionOut(BaseModel):
    id: uuid.UUID
    name: str
    enabled: bool
    key_prefix: str
    #: Path of the address to give the app, below this server's own address.
    hook_path: str
    mappings: list[Mapping]
    unmatched: list[UnmatchedOut]
    last_event: str | None
    last_event_at: datetime | None
    app: str | None


class ConnectionWithKey(ConnectionOut):
    #: Shown once.
    key: str


def _fields(c: ImportConnection) -> dict:
    return {
        "id": c.id, "name": c.name, "enabled": c.enabled, "key_prefix": c.key_prefix,
        "hook_path": f"/api/v1/import-hooks/{c.id}",
        "mappings": c.mappings, "unmatched": c.unmatched,
        "last_event": c.last_event, "last_event_at": c.last_event_at, "app": c.app,
    }


async def _check_libraries(session: AsyncSession, mappings: list[Mapping]) -> list[dict]:
    allowed = {lib.id for lib in await _libraries(session)}
    if any(m.library_id not in allowed for m in mappings):
        raise HTTPException(
            422, "a folder is assigned to a library that does not exist or belongs to an agent"
        )
    return [m.model_dump(mode="json") for m in mappings]


async def _get(session: AsyncSession, connection_id: uuid.UUID) -> ImportConnection:
    row = await session.get(ImportConnection, connection_id, with_for_update=True)
    if row is None:
        raise HTTPException(404, "Import connection not found")
    return row


async def _save(session: AsyncSession) -> None:
    try:
        await session.commit()
    except IntegrityError as exc:
        await session.rollback()
        raise HTTPException(409, "there is already a connection with this name") from exc


@router.get("", dependencies=[Depends(require_scope("admin"))])
async def list_connections(session: AsyncSession = Depends(get_session)) -> list[ConnectionOut]:
    rows = (
        await session.execute(select(ImportConnection).order_by(ImportConnection.name))
    ).scalars()
    return [ConnectionOut(**_fields(c)) for c in rows]


@router.post("", status_code=201, dependencies=[Depends(require_scope("admin"))])
async def create_connection(
    body: ConnectionIn, request: Request, session: AsyncSession = Depends(get_session)
) -> ConnectionWithKey:
    key, prefix, key_hash = generate_key()
    row = ImportConnection(
        name=body.name,
        key_prefix=prefix,
        key_hash=key_hash,
        mappings=await _check_libraries(session, body.mappings),
    )
    session.add(row)
    await _save(session)
    await session.refresh(row)
    await audit.emit(
        audit.IMPORT_CONNECTION_CREATED, request=request,
        details={"connection_id": str(row.id), "name": row.name},
    )
    return ConnectionWithKey(**_fields(row), key=key)


@router.patch("/{connection_id}", dependencies=[Depends(require_scope("admin"))])
async def update_connection(
    connection_id: uuid.UUID,
    body: ConnectionPatch,
    request: Request,
    session: AsyncSession = Depends(get_session),
) -> ConnectionOut:
    row = await _get(session, connection_id)
    if body.name is not None:
        if not body.name.strip():
            raise HTTPException(422, "enter a name")
        row.name = body.name.strip()
    if body.enabled is not None:
        row.enabled = body.enabled
    queued = 0
    if body.mappings is not None:
        row.mappings = await _check_libraries(session, body.mappings)
        # What was waiting for this assignment is scanned now.
        queued, row.unmatched = await _note(
            session, row, await _libraries(session), list(row.unmatched)
        )
    await _save(session)
    if queued:
        await schedule()
    await audit.emit(
        audit.IMPORT_CONNECTION_UPDATED, request=request,
        details={"connection_id": str(row.id), "fields": sorted(body.model_fields_set)},
    )
    return ConnectionOut(**_fields(row))


@router.post("/{connection_id}/key", dependencies=[Depends(require_scope("admin"))])
async def replace_key(
    connection_id: uuid.UUID, request: Request, session: AsyncSession = Depends(get_session)
) -> ConnectionWithKey:
    """A new key; the old one stops working at once."""
    row = await _get(session, connection_id)
    key, row.key_prefix, row.key_hash = generate_key()
    await session.commit()
    await audit.emit(
        audit.IMPORT_CONNECTION_KEY_REPLACED, request=request,
        details={"connection_id": str(row.id), "name": row.name},
    )
    return ConnectionWithKey(**_fields(row), key=key)


@router.delete("/{connection_id}", status_code=204, dependencies=[Depends(require_scope("admin"))])
async def delete_connection(
    connection_id: uuid.UUID, request: Request, session: AsyncSession = Depends(get_session)
) -> None:
    row = await _get(session, connection_id)
    name = row.name
    await session.delete(row)
    await session.commit()
    await audit.emit(
        audit.IMPORT_CONNECTION_DELETED, request=request,
        details={"connection_id": str(connection_id), "name": name},
    )
