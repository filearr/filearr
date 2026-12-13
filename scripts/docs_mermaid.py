#!/usr/bin/env python3
"""Vendor mermaid into the bundled manual, and check the built site uses it.

The manual is served under the app's own CSP (backend/filearr/headers.py),
whose script-src is 'self' plus inline-script hashes: no third-party script
origin. mkdocs-material loads mermaid from unpkg unless a global ``mermaid``
already exists, so the docs build ships a pinned copy and mkdocs.yml loads it
through ``extra_javascript``. Offline installs get the diagrams too.

Integrity: the release tarball comes from the npm registry and must match the
committed ``sha512`` (the registry's own ``dist.integrity`` for that version);
any mismatch fails the build. Standard library only (no new dependency).

    python3 scripts/docs_mermaid.py fetch           # before `mkdocs build`
    python3 scripts/docs_mermaid.py check site/     # after it

Bumping: change VERSION and INTEGRITY together, from
``https://registry.npmjs.org/mermaid/<version>`` -> ``dist.integrity``. Keep to
the major mkdocs-material expects (it pins ``mermaid@11`` for its CDN load).
"""

from __future__ import annotations

import base64
import hashlib
import io
import re
import sys
import tarfile
import urllib.request
from pathlib import Path

VERSION = "11.17.2"
INTEGRITY = "sha512-V6K3C8EBdEsPFZXSKMJe6ppQOENxuHARr9GvHX4hh47lAbhMRD9qf4oEK7LoaRQxULMa80/qt5gHO73aCleBBg=="
TARBALL_URL = f"https://registry.npmjs.org/mermaid/-/mermaid-{VERSION}.tgz"
MEMBER = "package/dist/mermaid.min.js"

REPO = Path(__file__).resolve().parent.parent
#: Path inside docs_dir (mkdocs.yml) and therefore inside the built site.
SITE_PATH = "assets/vendor/mermaid.min.js"
TARGET = REPO / "docs-site" / SITE_PATH


class IntegrityError(Exception):
    pass


def sri(data: bytes) -> str:
    return "sha512-" + base64.b64encode(hashlib.sha512(data).digest()).decode("ascii")


def verify(data: bytes, integrity: str = INTEGRITY) -> None:
    got = sri(data)
    if got != integrity:
        raise IntegrityError(
            f"mermaid {VERSION} tarball integrity mismatch: got {got}, want {integrity}"
        )


def extract(data: bytes) -> bytes:
    """The minified UMD bundle from a verified tarball."""
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tar:
        member = tar.getmember(MEMBER)
        if not member.isfile():
            raise IntegrityError(f"{MEMBER} is not a regular file")
        f = tar.extractfile(member)
        assert f is not None
        return f.read()


def fetch(target: Path = TARGET) -> Path:
    with urllib.request.urlopen(TARBALL_URL, timeout=120) as r:  # noqa: S310 (fixed https URL)
        data = r.read()
    verify(data)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(extract(data))
    return target


_SCRIPT_SRC = re.compile(r"<script\b[^>]*\bsrc\s*=\s*[\"']?([^\"'\s>]+)", re.I)


def check_site(site: Path) -> list[str]:
    """Problems with a built site (empty = fine): the vendored mermaid must be
    there, every page must load it, and no page may load a script from
    another origin."""
    problems: list[str] = []
    if not (site / SITE_PATH).is_file():
        problems.append(f"missing {SITE_PATH} (run `docs_mermaid.py fetch` before mkdocs build)")
    pages = sorted(site.rglob("*.html"))
    if not pages:
        problems.append("no HTML pages")
    for page in pages:
        html = page.read_text("utf-8", errors="replace")
        srcs = _SCRIPT_SRC.findall(html)
        rel = page.relative_to(site)
        for src in srcs:
            if re.match(r"^(?:[a-z][a-z0-9+.-]*:)?//", src, re.I):
                problems.append(f"{rel}: external script {src}")
        if not any(s.endswith(SITE_PATH) for s in srcs):
            problems.append(f"{rel}: does not load {SITE_PATH}")
    return problems


def main(argv: list[str]) -> int:
    if len(argv) >= 1 and argv[0] == "fetch":
        try:
            print(f"mermaid {VERSION} -> {fetch()}")
        except IntegrityError as e:
            print(f"error: {e}", file=sys.stderr)
            return 1
        return 0
    if len(argv) == 2 and argv[0] == "check":
        problems = check_site(Path(argv[1]))
        for p in problems:
            print(f"error: {p}", file=sys.stderr)
        if not problems:
            print(f"ok: {argv[1]} loads the vendored mermaid {VERSION} and no external script")
        return 1 if problems else 0
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
