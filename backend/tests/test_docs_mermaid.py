"""P10 fix wave (I3): the bundled manual vendors mermaid instead of loading it
from unpkg, so the /docs CSP needs no third-party script origin.

scripts/docs_mermaid.py fetches a pinned release from the npm registry,
verifies it against the committed sha512 (failing on a mismatch), and checks a
built site loads the local copy and no external script. These tests cover the
script's logic offline, plus the wiring: mkdocs.yml loads the vendored file and
every docs build path (Dockerfile docs stage, Pages workflow) fetches before
and checks after `mkdocs build`."""

from __future__ import annotations

import importlib.util
import io
import re
import sys
import tarfile
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]


def _load():
    path = REPO / "scripts" / "docs_mermaid.py"
    spec = importlib.util.spec_from_file_location("docs_mermaid", path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules["docs_mermaid"] = mod
    spec.loader.exec_module(mod)
    return mod


dm = _load()


def _tarball(files: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for name, data in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return buf.getvalue()


def test_pinned_exact_version_and_sha512():
    assert re.fullmatch(r"\d+\.\d+\.\d+", dm.VERSION)
    assert dm.VERSION.startswith("11."), "mkdocs-material initialises mermaid@11"
    assert re.fullmatch(r"sha512-[A-Za-z0-9+/]{86}==", dm.INTEGRITY)
    assert dm.TARBALL_URL == f"https://registry.npmjs.org/mermaid/-/mermaid-{dm.VERSION}.tgz"


def test_verify_accepts_the_matching_tarball_and_rejects_any_other():
    data = _tarball({dm.MEMBER: b"window.mermaid={};"})
    dm.verify(data, dm.sri(data))
    with pytest.raises(dm.IntegrityError, match="integrity mismatch"):
        dm.verify(data + b"x", dm.sri(data))
    with pytest.raises(dm.IntegrityError):
        dm.verify(data)  # not the pinned release


def test_extract_returns_the_minified_bundle():
    data = _tarball({"package/package.json": b"{}", dm.MEMBER: b"window.mermaid={};"})
    assert dm.extract(data) == b"window.mermaid={};"
    with pytest.raises(KeyError):
        dm.extract(_tarball({"package/other.js": b""}))


def _site(tmp_path: Path, pages: dict[str, str], vendored: bool = True) -> Path:
    site = tmp_path / "site"
    for rel, html in pages.items():
        p = site / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(html)
    if vendored:
        v = site / dm.SITE_PATH
        v.parent.mkdir(parents=True, exist_ok=True)
        v.write_text("window.mermaid={};")
    return site


BUNDLE = '<script src="../assets/javascripts/bundle.js"></script>'
LOCAL = BUNDLE + '<script src="../assets/vendor/mermaid.min.js"></script>'


def test_check_site_passes_a_site_loading_only_its_own_scripts(tmp_path):
    site = _site(tmp_path, {"index.html": LOCAL, "agents/index.html": LOCAL})
    assert dm.check_site(site) == []


@pytest.mark.parametrize(
    "src",
    [
        "https://unpkg.com/mermaid@11/dist/mermaid.min.js",
        "//cdn.jsdelivr.net/npm/mermaid@11",
        "HTTP://example.com/x.js",
    ],
)
def test_check_site_flags_an_external_script(tmp_path, src):
    site = _site(tmp_path, {"index.html": LOCAL + f"<script src='{src}'></script>"})
    assert dm.check_site(site) == [f"index.html: external script {src}"]


def test_check_site_flags_a_missing_vendored_file_and_a_page_without_it(tmp_path):
    site = _site(
        tmp_path,
        {"index.html": LOCAL, "agents/index.html": BUNDLE},
        vendored=False,
    )
    problems = dm.check_site(site)
    assert any("missing assets/vendor/mermaid.min.js" in p for p in problems)
    assert any(p.startswith("agents/index.html: does not load") for p in problems)


def test_mkdocs_loads_the_vendored_copy():
    text = (REPO / "mkdocs.yml").read_text()
    block = re.search(r"^extra_javascript:\n((?:\s+- .+\n)+)", text, re.M)
    assert block, "mkdocs.yml has no extra_javascript"
    assert f"- {dm.SITE_PATH}" in block.group(1)
    assert "unpkg" not in text and "jsdelivr" not in text


@pytest.mark.parametrize("path", ["Dockerfile", ".github/workflows/pages.yml"])
def test_every_docs_build_fetches_before_and_checks_after(path):
    text = (REPO / path).read_text()
    fetch = text.index("docs_mermaid.py fetch")
    build = text.index("mkdocs build --strict")
    check = text.index("docs_mermaid.py check site")
    assert fetch < build < check
