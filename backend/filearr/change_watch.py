"""Notice when a scan finds that very many files changed at once.

Ransomware, a broken program or an accident leaves a library full of files that are
renamed, unreadable or gone, and a scan would record that as calmly as any other day.
A :class:`Watch` collects hints while a scan runs; :func:`finish` opens a small sample
of the files afterwards and, when it looks wrong, keeps a warning that stays on the
Health page until an administrator has looked at it. Nothing is blocked: Filearr can
only read the files.
"""

from __future__ import annotations

import asyncio
import os
import random
import time
from collections import Counter
from dataclasses import dataclass, field
from datetime import UTC, datetime

from filearr.content_type import HEAD_BYTES, looks_like_text

#: ``libraries.change_limit_pct`` when it is not set; 0 switches the warning off.
DEFAULT_LIMIT_PCT = 20
#: Below this many files a high percentage means nothing.
MIN_FILES = 100
#: This many files with the same new ending are no coincidence.
MIN_ENDING = 20
#: Changed files that no longer are what their name says: at least this many, and at
#: least this share of those looked at (some files never had the right ending).
MIN_UNREADABLE = 10
UNREADABLE_SHARE = 0.25
SAMPLE = 200
EXAMPLES = 5
LOOK_SECONDS = 60.0

PROBLEM, WARN = "problem", "warn"

_TEXT = frozenset(
    "txt md csv tsv json xml html htm css js py sh ini cfg conf yaml yml toml log sql nfo srt "
    "vtt ass tex svg".split()
)
_BINARY = frozenset(
    "jpg jpeg png gif webp bmp tif tiff heic heif avif psd cr2 cr3 nef arw dng mp4 m4v mov m4a m4b "
    "mkv webm avi wav mp3 flac ogg opus pdf docx xlsx pptx odt ods odp epub cbz 3mf zip doc xls "
    "ppt msg 7z rar cbr gz tgz bz2 xz zst".split()
)
#: Beginnings of the formats above. Any of them will do: a JPEG named ``.png`` is fine.
_STARTS = (
    b"\xff\xd8\xff", b"\x89PNG", b"GIF8", b"RIFF", b"BM", b"II*\x00", b"MM\x00*", b"8BPS",
    b"\x1aE\xdf\xa3", b"ID3", b"fLaC", b"OggS", b"PK\x03\x04", b"PK\x05\x06",
    b"\xd0\xcf\x11\xe0", b"7z\xbc\xaf\x27\x1c", b"Rar!", b"\x1f\x8b", b"BZh",
    b"\xfd7zXZ\x00", b"\x28\xb5\x2f\xfd",
)
_MP4_BOXES = (b"ftyp", b"moov", b"mdat", b"wide", b"free", b"skip", b"pnot")


def _extension(path: str) -> str:
    return os.path.splitext(path)[1][1:].lower()


def fits(extension: str, head: bytes) -> bool | None:
    """Whether a file that starts with ``head`` can be what ``extension`` says.
    None: not a type we can tell, or an empty file."""
    if not head:
        return None
    if extension in _TEXT:
        return looks_like_text(head)
    if extension not in _BINARY:
        return None
    return (
        head.startswith(_STARTS)
        or head[4:8] in _MP4_BOXES
        or (head[0] == 0xFF and len(head) > 1 and head[1] & 0xE0 == 0xE0)  # MP3 without a tag
        or b"%PDF" in head[:1024]
    )


class _Sample:
    """A fair choice of at most ``SAMPLE`` out of any number of paths."""

    def __init__(self) -> None:
        self.seen = 0
        self.kept: list = []

    def add(self, entry) -> None:
        self.seen += 1
        if len(self.kept) < SAMPLE:
            self.kept.append(entry)
        elif (slot := random.randrange(self.seen)) < SAMPLE:
            self.kept[slot] = entry


@dataclass
class Hints:
    """What a finished walk leaves to look at."""

    #: The whole library was walked to its end, so shares of it mean something.
    full: bool
    before: int
    changed: int
    changed_sample: list[str]
    gone: int
    gone_sample: list[str]
    ending: str | None
    ending_count: int
    #: (new path, path of the file it replaced)
    ending_sample: list[tuple[str, str]]
    folder: str


class Watch:
    """Fed by the scan loop. ``existing``: the scan's ``{rel_path: known row}``."""

    def __init__(self, existing: dict) -> None:
        self._existing = existing
        self._changed = _Sample()
        self._pairs: list[tuple[str, str]] = []

    def modified(self, rel: str) -> None:
        if (ext := _extension(rel)) in _BINARY or ext in _TEXT:
            self._changed.add(rel)

    def arrived(self, rel: str) -> None:
        """A path that is not in the catalog: is it ``photo.jpg.locked`` for a known
        ``photo.jpg``? Also ``photo.jpg.id-7.[x@y.z].locked``."""
        start, cut = rel.rfind("/") + 2, len(rel)
        for _ in range(5):
            cut = rel.rfind(".", start, cut)
            if cut < 0:
                return
            if rel[:cut] in self._existing:
                self._pairs.append((rel, rel[:cut]))
                return

    def settle(self, *, full: bool, changed: int, gone: list[str], moved: set[str]) -> Hints:
        """``moved``: ids of rows that live on under another path."""
        replaced: dict[str, list[tuple[str, str]]] = {}
        for new, old in self._pairs:
            known = self._existing[old]
            if not known.seen and known.status == "active" and str(known.id) not in moved:
                replaced.setdefault(os.path.splitext(new)[1].lower(), []).append((new, old))
        ending, pairs = max(replaced.items(), key=lambda e: len(e[1]), default=(None, []))
        if len(pairs) < MIN_ENDING:
            ending, pairs = None, []
        return Hints(
            full=full,
            before=sum(1 for k in self._existing.values() if k.status == "active"),
            changed=changed,
            changed_sample=self._changed.kept,
            gone=len(gone),
            gone_sample=random.sample(gone, min(SAMPLE, len(gone))),
            ending=ending,
            ending_count=len(pairs),
            ending_sample=random.sample(pairs, min(SAMPLE, len(pairs))),
            folder=_common_folder([new for new, _ in pairs]),
        )


def _common_folder(paths: list[str]) -> str:
    """The deepest folder that holds nearly all ``paths`` ('' = the library)."""
    folder = ""
    while paths:
        depth = len(folder) + 1 if folder else 0
        below = Counter(p[: p.find("/", depth)] for p in paths if p.find("/", depth) > 0)
        name, count = max(below.items(), key=lambda e: e[1], default=("", 0))
        if count < 0.9 * len(paths):
            break
        folder = name
        paths = [p for p in paths if p.startswith(folder + "/")]
    return folder


@dataclass
class Looked:
    """What opening the samples showed."""

    checked: int = 0
    unreadable: list[str] = field(default_factory=list)
    gone_checked: int = 0
    gone_really: int = 0
    ending_checked: int = 0
    ending_harmless: int = 0


def look(root: str, hints: Hints, deadline: float) -> Looked:
    """Reads the disk. Stops at ``deadline`` with what it has."""
    out = Looked()

    def head(rel: str) -> bytes | None:
        if time.monotonic() > deadline:
            raise TimeoutError
        try:
            with open(os.path.join(root, rel), "rb") as fh:
                return fh.read(HEAD_BYTES)
        except OSError:
            return None

    try:
        for new, old in hints.ending_sample:
            if (data := head(new)) is not None:
                out.ending_checked += 1
                # Renamed only, or compressed: still a file that can be opened.
                out.ending_harmless += bool(
                    fits(_extension(old), data) or fits(_extension(new), data)
                )
        for rel in hints.changed_sample:
            if (data := head(rel)) is not None:
                ok = fits(_extension(rel), data)
                out.checked += ok is not None
                if ok is False:
                    out.unreadable.append(rel)
        for rel in hints.gone_sample:
            if time.monotonic() > deadline:
                break
            out.gone_checked += 1
            out.gone_really += not os.path.lexists(os.path.join(root, rel))
    except TimeoutError:
        pass
    return out


def judge(hints: Hints, looked: Looked, limit_pct: int) -> dict | None:
    """The facts of a warning, or None when nothing is unusual."""
    ending = hints.ending
    if ending and looked.ending_checked and looked.ending_harmless * 2 >= looked.ending_checked:
        ending = None
    bad = len(looked.unreadable)
    unreadable = bad >= MIN_UNREADABLE and bad >= looked.checked * UNREADABLE_SHARE
    gone = hints.gone
    if looked.gone_checked:  # a file that is merely excluded now is still on the disk
        gone = round(gone * looked.gone_really / looked.gone_checked)
    touched = hints.changed + gone
    many = hints.full and touched >= MIN_FILES and touched * 100 >= hints.before * limit_pct
    if not (ending or unreadable or many):
        return None
    if ending:
        examples = [new for new, _ in hints.ending_sample]
    else:
        examples = looked.unreadable or hints.changed_sample or hints.gone_sample
    return {
        "severity": PROBLEM if ending or unreadable else WARN,
        "ending": ending,
        "ending_count": hints.ending_count if ending else 0,
        "folder": hints.folder if ending else "",
        "unreadable": bad if unreadable else 0,
        "checked": looked.checked,
        "changed": hints.changed,
        "gone": gone,
        "before": hints.before,
        "examples": examples[:EXAMPLES],
    }


def describe(library: str, facts: dict) -> tuple[str, str]:
    """(what happened, what it may mean) for the Health page and the alert."""
    changed, gone = facts["changed"], facts["gone"]
    counts = f"This scan found {changed:,} changed and {gone:,} vanished files."
    if facts["ending"]:
        where = f"{library}/{facts['folder']}" if facts["folder"] else library
        text = f"{facts['ending_count']:,} files in {where} now end in {facts['ending']}"
        meaning = "Their originals are gone. Ransomware does this."
    elif facts["unreadable"]:
        text = f"Changed files in {library} can no longer be opened"
        meaning = (
            f"{facts['unreadable']} of {facts['checked']} looked at are not what their name says. "
            "They may be encrypted or damaged."
        )
    else:
        text = f"{changed + gone:,} files in {library} changed or vanished at once"
        meaning = f"That is {min(1.0, (changed + gone) / max(1, facts['before'])):.0%} of it."
        if facts["checked"]:
            meaning += " The changed files that were looked at can still be opened."
    parts = [meaning, counts]
    if facts["examples"]:
        parts.append(f"For example: {', '.join(facts['examples'][:3])}.")
    return text, " ".join(parts)


async def finish(session, library, run_id, hints: Hints) -> dict | None:
    """Look at the samples, and keep and announce a warning if there is reason to.
    Commits. Returns the warning's facts."""
    limit = library.change_limit_pct
    limit = DEFAULT_LIMIT_PCT if limit is None else limit
    if not limit or not (hints.ending or hints.changed_sample or hints.full):
        return None
    looked = await asyncio.wait_for(
        asyncio.to_thread(look, library.root_path, hints, time.monotonic() + LOOK_SECONDS),
        LOOK_SECONDS * 2,
    )
    facts = judge(hints, looked, limit)
    if facts is not None:
        await _keep(session, library, run_id, facts)
    return facts


async def _keep(session, library, run_id, facts: dict) -> None:
    from sqlalchemy import or_
    from sqlalchemy.dialects.postgresql import insert

    from filearr.alerts.ops import emit_mass_change
    from filearr.models import ChangeWarning

    now = datetime.now(UTC)
    stmt = insert(ChangeWarning).values(
        library_id=library.id, scan_run_id=run_id, severity=facts["severity"], facts=facts,
        created_at=now, updated_at=now,
    )
    kept = (
        await session.execute(
            stmt.on_conflict_do_update(
                index_elements=["library_id"],
                index_where=ChangeWarning.checked_at.is_(None),
                set_={
                    "scan_run_id": stmt.excluded.scan_run_id,
                    "severity": stmt.excluded.severity,
                    "facts": stmt.excluded.facts,
                    "updated_at": stmt.excluded.updated_at,
                },
                # A milder one must not hide what nobody has looked at yet.
                where=or_(
                    ChangeWarning.severity == WARN, stmt.excluded.severity == PROBLEM
                ),
            ).returning(ChangeWarning.id, ChangeWarning.created_at)
        )
    ).first()
    await session.commit()
    if kept is not None and (kept.created_at == now or facts["severity"] == PROBLEM):
        await emit_mass_change(session, library=library, run_id=run_id, facts=facts, now=now)
