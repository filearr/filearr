"""Second look at files whose extension means two different things.

The taxonomy classifies by extension alone, which is right for nearly every file
and wrong for a few collisions (live 2026-12: 4,500 TypeScript ``.ts`` files fed to
ffprobe as MPEG-TS video, 84 % of all extract errors). The extract worker already
opens each file to hash it, so for JUST these names it also reads a small prefix
and corrects the classification. The scan walk stays extension-only.

A corrected row is stamped ``metadata_[CONTENT_GROUP_KEY]`` so a later taxonomy
reclassify (which re-derives from the extension) keeps the correction.
"""

from __future__ import annotations

from pathlib import PurePath

#: ``metadata_`` key holding the file_group that the CONTENT decided.
CONTENT_GROUP_KEY = "_content_group"
HEAD_BYTES = 4096

#: ext -> the group its extension implies; only that reading is second-guessed,
#: so an operator who re-homed the extension keeps their choice.
_AMBIGUOUS = {"ts": "video", "mts": "video", "idx": "subtitle"}

_VOBSUB_MAGIC = b"# VobSub index file"
_FRONTPAGE_DIR = "_vti_cnf"
_TEXT_CONTROLS = frozenset(b"\t\n\r\f\x1b")


def _extension(path: str) -> str:
    return PurePath(path).suffix.lstrip(".").lower()


def _in_frontpage_dir(path: str) -> bool:
    return PurePath(path).parent.name.lower() == _FRONTPAGE_DIR


def is_ambiguous(path: str) -> bool:
    """Whether :func:`content_group` needs to see this file's first bytes."""
    return _extension(path) in _AMBIGUOUS or _in_frontpage_dir(path)


def looks_like_text(head: bytes) -> bool:
    """Plain text (any ASCII-compatible encoding, or BOM-marked UTF-16)."""
    if not head:
        return False
    if head.startswith((b"\xff\xfe", b"\xfe\xff")):
        return True
    if b"\x00" in head:
        return False
    controls = sum(1 for b in head if b < 0x20 and b not in _TEXT_CONTROLS)
    return controls * 50 < len(head)


def content_group(path: str, head: bytes, extension_group: str) -> str | None:
    """The group the content says, or ``None`` to keep the extension's."""
    if _in_frontpage_dir(path) and head.startswith(b"vti_encoding:"):
        # FrontPage keeps a same-named text record per page asset (logo.gif).
        return "config-data"
    ext = _extension(path)
    if _AMBIGUOUS.get(ext) != extension_group:
        return None
    if ext == "idx":
        return None if head.lstrip(b"\xef\xbb\xbf").startswith(_VOBSUB_MAGIC) else "other"
    name = PurePath(path).name.lower()
    if looks_like_text(head) or name.endswith((".d.ts", ".d.mts")):
        return "source-code"
    return None
