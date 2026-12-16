"""The file name a download is saved under."""

from __future__ import annotations

import unicodedata
from urllib.parse import quote


def content_disposition(filename: str, disposition: str = "attachment") -> str:
    """``attachment; filename="<ascii>"`` plus, when the name is not plain ASCII,
    the RFC 5987 ``filename*=UTF-8''<pct-encoded>`` form. The quoted fallback
    keeps accented letters' base form and replaces anything else unsafe in a
    quoted-string (non-ASCII, quotes, backslashes, control chars) with ``_``.
    ``disposition`` must be ``attachment`` or ``inline`` (ValueError otherwise)."""
    if disposition not in ("attachment", "inline"):
        raise ValueError(f"disposition must be 'attachment' or 'inline', got {disposition!r}")
    folded = unicodedata.normalize("NFKD", filename)
    fallback = "".join(
        ch
        if 0x20 <= ord(ch) < 0x7F and ch not in '"\\'
        else ("" if unicodedata.combining(ch) else "_")
        for ch in folded
    )
    value = f'{disposition}; filename="{fallback}"'
    if fallback != filename:
        value += "; filename*=UTF-8''" + quote(filename, safe="")
    return value
