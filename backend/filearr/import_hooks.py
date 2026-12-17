"""What Sonarr, Radarr and Lidarr say when they import, rename or delete files, and
the plain ``{"path": ...}`` any other tool can send.

Pure functions: turn one of their webhook messages into folders to scan, and a
folder as THEY name it into a library and a path inside it. Field names follow the
apps' own source (``NzbDrone.Core/Notifications/Webhook``, December 2026). Everything
in a message is untrusted text: it only ever selects a folder below a library root,
and the scan decides what changed there.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from typing import Any

#: Messages about files that are there now, and about things that are gone.
_ARRIVED = frozenset({"Download", "Rename", "Retag"})
_FILE_GONE = frozenset({"EpisodeFileDelete", "MovieFileDelete"})
#: ``deletedFiles`` says whether the files went too, or only the app's own entry.
_OWNER_GONE = frozenset({"SeriesDelete", "MovieDelete", "ArtistDelete", "AlbumDelete"})

_FILE_KEYS = (
    "episodeFile", "episodeFiles", "movieFile", "movieFiles", "trackFile", "trackFiles",
    "renamedEpisodeFiles", "renamedMovieFiles", "renamedTrackFiles",
)
_OWNER_KEYS = ("series", "movie", "artist")

#: How a plain request is shown on the connection.
SCAN_REQUEST = "Scan request"

#: A season pack is a few dozen files in one or two folders.
MAX_FOLDERS = 200
MAX_PATH = 4096

_WINDOWS = re.compile(r"^(?:[A-Za-z]:|\\\\)")


@dataclass
class Message:
    event: str
    app: str
    #: folder -> a file that should be in it (None: nothing to wait for).
    folders: dict[str, str | None] = field(default_factory=dict)
    #: A folder that is missing on disk was deleted, rather than not there yet.
    gone: bool = False


def clean_path(raw: Any) -> str | None:
    """An absolute path with ``/`` separators and no trailing one, or None for
    anything that is not a plain absolute path."""
    if not isinstance(raw, str) or not raw or len(raw) > MAX_PATH or "\x00" in raw:
        return None
    path = raw.strip()
    windows = bool(_WINDOWS.match(path))
    if windows:
        path = path.replace("\\", "/")
    elif not path.startswith("/"):
        return None
    lead = "//" if path.startswith("//") and windows else "" if windows else "/"
    parts = [p for p in path.split("/") if p]
    if not parts or any(p in (".", "..") for p in parts):
        return None
    return lead + "/".join(parts)


def _parent(path: str) -> str | None:
    head = path.rsplit("/", 1)[0]
    return head or None


def _as_dicts(value: Any) -> list[dict]:
    values = value if isinstance(value, list) else [value]
    return [v for v in values if isinstance(v, dict)]


def _read_request(body: dict) -> Message:
    """``{"path": a file or folder, or a list of them, "deleted": true}``."""
    given = body.get("path")
    given = given if isinstance(given, list) else [given]
    if not any(given):
        raise ValueError('send the changed file or folder as "path"')
    if len(given) > MAX_FOLDERS:
        raise ValueError(f"send at most {MAX_FOLDERS} paths at once")
    message = Message(event=SCAN_REQUEST, app="")
    message.gone = body.get("deleted") is True or str(body.get("deleted")).lower() in ("true", "1")
    for raw in given:
        path = clean_path(raw)
        if path is None:
            raise ValueError("each path must be a full path, such as /downloads/film")
        # The scan itself finds out whether this is a file or a folder.
        message.folders[path] = None if message.gone else path
    return message


def read_message(body: dict) -> Message:
    """The folders a message is about. No folders: nothing to do for this one.
    ValueError: it is not a message we know."""
    if "eventType" not in body:
        return _read_request(body)
    event = str(body.get("eventType") or "")[:60]
    message = Message(event=event, app=str(body.get("instanceName") or "")[:100])
    owner = next((body[k] for k in _OWNER_KEYS if isinstance(body.get(k), dict)), {})
    home = clean_path(owner.get("path") or owner.get("folderPath"))

    def add(folder: str | None, expected: str | None = None) -> None:
        full = len(message.folders) >= MAX_FOLDERS
        if folder is None or (full and folder not in message.folders):
            return
        message.folders[folder] = expected or message.folders.get(folder)

    def location(entry: dict, key: str = "path", relative: str = "relativePath") -> str | None:
        path = clean_path(entry.get(key))
        if path is None and home and isinstance(entry.get(relative), str):
            path = clean_path(f"{home}/{entry[relative]}")  # older versions send only this
        return path

    if event in _OWNER_GONE:
        if body.get("deletedFiles") is True:
            message.gone = True
            add(home)
        return message
    if event not in _ARRIVED and event not in _FILE_GONE:
        return message

    for key in _FILE_KEYS:
        for entry in _as_dicts(body.get(key)):
            path = location(entry)
            if path:
                add(_parent(path), None if event in _FILE_GONE else path)
            before = location(entry, "previousPath", "previousRelativePath")
            if before:
                add(_parent(before))
                message.gone = True  # its old folder may have been removed
    replaced = _as_dicts(body.get("deletedFiles"))
    for entry in replaced:
        path = location(entry)
        if path:
            add(_parent(path))
    message.gone = message.gone or event in _FILE_GONE or bool(replaced)
    if not message.folders:
        add(home)
    return message


def _below(path: str, prefix: str) -> str | None:
    """The rest of ``path`` under ``prefix`` ('' when equal), or None."""
    same = (lambda s: s.casefold()) if _WINDOWS.match(prefix) or prefix.startswith("//") else str
    if same(path) == same(prefix):
        return ""
    if same(path).startswith(same(prefix) + "/"):
        return path[len(prefix) + 1 :]
    return None


@dataclass(frozen=True)
class Place:
    library_id: str
    rel_path: str


def find_place(path: str, mappings: list[dict], libraries: list) -> Place | None:
    """Where ``path`` is in the catalog. ``mappings`` are the connection's own
    ``{path, library_id, folder}``; a library's root and native prefix count as
    mappings too. The longest match wins, the connection's own first."""
    known = {str(lib.id) for lib in libraries}
    candidates = [
        (clean_path(m.get("path")), str(m.get("library_id")), m.get("folder") or "", 1)
        for m in mappings
    ]
    for lib in libraries:
        for prefix in (lib.root_path, lib.native_prefix):
            candidates.append((clean_path(prefix), str(lib.id), "", 0))
    best: tuple[int, int, Place] | None = None
    for prefix, library_id, folder, own in candidates:
        if prefix is None or library_id not in known:
            continue
        rest = _below(path, prefix)
        if rest is None:
            continue
        rel = "/".join(p for p in (folder.strip("/"), rest) if p)
        rank = (own, len(prefix))
        if best is None or rank > best[:2]:
            best = (*rank, Place(library_id, rel))
    return best[2] if best else None


#: Folders looked at directly below a library root when guessing a mapping.
_GUESS_SUBFOLDERS = 200


def guess_mapping(path: str, roots: list[tuple[str, str]]) -> dict | None:
    """A mapping that would make ``path`` fit, found by looking for its last folders
    on disk: ``/tv/Show/Season 1`` fits a library that has ``Show/Season 1`` at its top
    or one folder down. Only a single possible answer is returned. Reads the disk."""
    lead = "//" if path.startswith("//") else "/" if path.startswith("/") else ""
    parts = path.strip("/").split("/")
    for cut in range(1, len(parts)):
        rest = parts[cut:]
        found: list[dict] = []
        for library_id, root in roots:
            places = [""]
            try:
                with os.scandir(root) as entries:
                    for entry in entries:
                        if len(places) > _GUESS_SUBFOLDERS:
                            break
                        if entry.is_dir(follow_symlinks=False):
                            places.append(entry.name)
            except OSError:
                continue
            for folder in places:
                if os.path.isdir(os.path.join(root, folder, *rest)):
                    found.append({
                        "path": lead + "/".join(parts[:cut]),
                        "library_id": library_id,
                        "folder": folder,
                    })
        if found:
            return found[0] if len(found) == 1 else None
    return None
