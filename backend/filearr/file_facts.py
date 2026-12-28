"""Which entries of ``items.metadata`` describe the contents of the file itself.

A reading adds its facts to what is stored. When the contents changed, facts that the
new reading did not find are wrong and have to go: a track that was removed, the
checksum of the old bytes. What other sources wrote stays."""

from __future__ import annotations

from typing import Any

#: Read from companion files (``tasks/associate.py``).
_COMPANIONS = ("nfo_", "jr_")
#: The other ``_`` entries are bookkeeping whose owners notice a change themselves.
_ABOUT_THE_READING = frozenset({
    "_extract_error", "_extract_error_kind", "_validation_errors", "_exif_error", "_ocr_error",
})


def not_from_contents(metadata: dict[str, Any] | None) -> dict[str, Any]:
    return {
        k: v for k, v in (metadata or {}).items()
        if k.startswith(_COMPANIONS) or (k.startswith("_") and k not in _ABOUT_THE_READING)
    }
