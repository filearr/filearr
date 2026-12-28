"""PDF thumbnails are drawn in a process of their own: PDFium breaks when several
threads use it, and one crash took the whole container down (live 2026-12-28)."""

from __future__ import annotations

import logging
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from filearr import thumbs as th

from .test_thumbnails_p12 import _make_pdf, _Settings

BACKEND = Path(__file__).resolve().parent.parent

# In a child of its own, so that a crash fails the test instead of ending pytest.
_MANY_THREADS = """
import sys, time
from concurrent.futures import ThreadPoolExecutor
from filearr.config import get_settings
from filearr.thumbs import generate_pdf_thumb
s, end = get_settings(), time.monotonic() + 4
def work(_):
    bad = 0
    while time.monotonic() < end:
        bad += generate_pdf_thumb(sys.argv[1], 0, s) is None
    return bad
with ThreadPoolExecutor(8) as ex:
    print("missing", sum(ex.map(work, range(8))), "pdfium", "pypdfium2" in sys.modules)
"""


def _busy_pdf(path: Path) -> str:
    """One page of text in six fonts, enough for threads to meet inside PDFium."""
    names = ("Helvetica", "Times-Roman", "Courier", "Helvetica-Bold", "Times-Italic", "Symbol")
    body = "BT " + "".join(
        f"/F{i % 6} {8 + i % 9} Tf 1 0 0 1 30 {760 - i * 11} Tm (Line {i} quick brown fox) Tj "
        for i in range(64)
    ) + "ET"
    fonts = "".join(f"/F{i} {5 + i} 0 R" for i in range(6))
    objects = [
        "<</Type/Catalog/Pages 2 0 R>>",
        "<</Type/Pages/Kids[3 0 R]/Count 1>>",
        "<</Type/Page/Parent 2 0 R/MediaBox[0 0 595 842]/Contents 4 0 R"
        f"/Resources<</Font<<{fonts}>>>>>>",
        f"<</Length {len(body)}>>stream\n{body}\nendstream",
        *(f"<</Type/Font/Subtype/Type1/BaseFont/{n}>>" for n in names),
    ]
    out, offsets = "%PDF-1.4\n", []
    for number, obj in enumerate(objects, 1):
        offsets.append(len(out))
        out += f"{number} 0 obj{obj}endobj\n"
    table = "".join(f"{o:010d} 00000 n \n" for o in offsets)
    size = len(objects) + 1
    out += (
        f"xref\n0 {size}\n0000000000 65535 f \n{table}"
        f"trailer<</Size {size}/Root 1 0 R>>startxref\n{len(out)}\n%%EOF"
    )
    path.write_text(out)
    return str(path)


def test_many_threads_can_draw_pdfs_at_once(tmp_path):
    proc = subprocess.run(
        [sys.executable, "-c", _MANY_THREADS, _busy_pdf(tmp_path / "a.pdf")],
        cwd=BACKEND, env={**os.environ, "PYTHONPATH": str(BACKEND)},
        capture_output=True, text=True, timeout=90,
    )
    assert proc.returncode == 0, proc.stderr[-600:]
    assert proc.stdout.split() == ["missing", "0", "pdfium", "False"]


@pytest.mark.parametrize(
    ("script", "said"), [("exec sleep 30", "timed out"), ("kill -KILL $$", "signal 9")]
)
def test_a_stuck_or_crashed_drawing_costs_only_that_thumbnail(
    tmp_path, monkeypatch, caplog, script, said
):
    class _Quick(_Settings):
        thumb_ffmpeg_timeout_s = 0.5

    fake = tmp_path / "python"
    fake.write_text(f"#!/bin/sh\n{script}\n")
    fake.chmod(0o755)
    monkeypatch.setattr(th.sys, "executable", str(fake))
    src = _make_pdf(str(tmp_path / "a.pdf"))
    start = time.monotonic()
    with caplog.at_level(logging.WARNING, "filearr.thumbs"):
        assert th.generate_pdf_thumb(src, th.TIER_GRID, _Quick()) is None
    assert time.monotonic() - start < 5
    assert said in caplog.text and "a.pdf" in caplog.text


def test_the_image_prints_a_crash_report():
    text = (BACKEND.parent / "Dockerfile").read_text()
    assert "PYTHONFAULTHANDLER=1" in text.split("AS runtime", 1)[1]
