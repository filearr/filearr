"""Decoding help for still images Pillow cannot open on its own.

* **HEIC/HEIF** — :func:`register_heif` plugs pillow-heif into Pillow once per
  process; every ``Image.open`` after that handles them (orientation applied).
* **Camera RAW** — Pillow has no RAW decoder, and some RAWs are TIFF enough that
  it "succeeds" with the tiny IFD0 thumbnail and wrong dimensions. So a RAW is
  never handed to Pillow: exiftool reports the real size and hands over the
  JPEG/TIFF preview the camera embedded. No demosaicing.
"""

from __future__ import annotations

import base64
import binascii
import io
import json
import logging
import subprocess
from dataclasses import dataclass, field
from pathlib import PurePath
from typing import Any

from filearr.exif import ExifError, _resolve
from filearr.file_groups import extensions_for_group

log = logging.getLogger("filearr.imaging")

#: Camera RAW extensions. ``dcm`` shares the taxonomy group but is DICOM, which
#: carries no camera preview (see :data:`DICOM_EXTS`).
DICOM_EXTS = frozenset({"dcm"})
RAW_EXTS = frozenset(extensions_for_group("raw-photo")) - DICOM_EXTS

#: Embedded previews, any of which a RAW may carry. The largest decodable wins.
_PREVIEW_TAGS = (
    "JpgFromRaw", "PreviewImage", "OtherImage", "ThumbnailImage", "PreviewTIFF", "ThumbnailTIFF",
)
#: Ceiling on exiftool's JSON (base64 previews). Real previews are under ~25 MB.
_MAX_PREVIEW_OUTPUT = 128 * 1024 * 1024

_heif_state: bool | None = None


def extension(path: str) -> str:
    return PurePath(path).suffix.lstrip(".").lower()


def is_raw(path: str) -> bool:
    return extension(path) in RAW_EXTS


def register_heif() -> bool:
    """Register the HEIF opener with Pillow (once). False when unavailable."""
    global _heif_state
    if _heif_state is None:
        try:
            from pillow_heif import register_heif_opener

            register_heif_opener()
            _heif_state = True
        except Exception:  # noqa: BLE001 - a missing native lib must not break other formats
            log.warning("pillow-heif unavailable; HEIC/HEIF files cannot be decoded")
            _heif_state = False
    return _heif_state


def _pixels(blob: bytes) -> int:
    """Pixel count from the header alone; 0 when Pillow cannot read it."""
    from PIL import Image

    try:
        with Image.open(io.BytesIO(blob)) as img:
            return img.width * img.height
    except Exception:  # noqa: BLE001 - hostile bytes; such a blob just ranks last
        return 0


@dataclass(frozen=True)
class RawInfo:
    """What exiftool knows about a RAW: real size, EXIF orientation, previews
    (largest first; empty unless asked for)."""

    width: int | None = None
    height: int | None = None
    orientation: int = 1
    previews: list[bytes] = field(default_factory=list)


def read_raw(
    path: str, *, exiftool_path: str, timeout_s: float, previews: bool = False
) -> RawInfo:
    """One exiftool call. Raises :class:`ExifError` when the file or tool fails."""
    argv = [_resolve(exiftool_path), "-json", "-n", "-charset", "filename=utf8"]
    if previews:
        argv.append("-b")
    argv += ["-ImageSize", "-Orientation"]
    if previews:
        argv += [f"-{tag}" for tag in _PREVIEW_TAGS]
    argv.append(path)
    try:
        proc = subprocess.run(  # noqa: S603 - fixed argv, no shell
            argv, capture_output=True, timeout=timeout_s, check=False
        )
    except subprocess.TimeoutExpired as exc:
        raise ExifError(f"exiftool timed out after {timeout_s:g}s") from exc
    except OSError as exc:
        raise ExifError(f"exiftool could not run: {exc}") from exc
    if len(proc.stdout) > _MAX_PREVIEW_OUTPUT:
        raise ExifError("embedded RAW previews are too large")
    try:
        tags: dict[str, Any] = json.loads(proc.stdout.decode("utf-8", "replace"))[0]
    except (ValueError, IndexError, KeyError) as exc:
        detail = proc.stderr.decode("utf-8", "replace").strip()[:200]
        raise ExifError(f"exiftool could not read the file: {detail or 'no output'}") from exc

    width = height = None
    size = str(tags.get("ImageSize") or "").replace("x", " ").split()
    if len(size) == 2 and all(s.isdigit() for s in size):
        width, height = (int(s) or None for s in size)
    orientation = tags.get("Orientation")
    if not isinstance(orientation, int) or not 1 <= orientation <= 8:
        orientation = 1

    blobs: list[bytes] = []
    for tag in _PREVIEW_TAGS if previews else ():
        value = tags.get(tag)
        if isinstance(value, str) and value.startswith("base64:"):
            try:
                blobs.append(base64.b64decode(value[7:], validate=True))
            except (binascii.Error, ValueError):
                continue
    # By pixels, not bytes: an uncompressed 160x120 TIFF thumbnail outweighs a
    # 640x480 JPEG preview (Epson, Pentax).
    blobs.sort(key=_pixels, reverse=True)
    return RawInfo(width, height, orientation, blobs)


def _turn(img, orientation: int | None):
    from PIL import Image

    turns = {
        2: Image.Transpose.FLIP_LEFT_RIGHT,
        3: Image.Transpose.ROTATE_180,
        4: Image.Transpose.FLIP_TOP_BOTTOM,
        5: Image.Transpose.TRANSPOSE,
        6: Image.Transpose.ROTATE_270,
        7: Image.Transpose.TRANSVERSE,
        8: Image.Transpose.ROTATE_90,
    }
    turn = turns.get(orientation)
    return img if turn is None else img.transpose(turn)


def upright(img):
    """Apply a loaded image's own EXIF orientation.

    Not ``ImageOps.exif_transpose``: that also rewrites the EXIF block and raises
    on a malformed one, which would cost the file its thumbnail. Formats whose
    decoder already rotated (TIFF, HEIF) report no orientation after loading."""
    try:
        orientation = img.getexif().get(0x0112)
    except Exception:  # noqa: BLE001 - broken EXIF; the picture itself is fine
        return img
    return _turn(img, orientation)


def orient(img, orientation: int):
    """Turn a RAW's embedded preview upright.

    Cameras store the preview as the sensor saw it and put the rotation in the
    RAW's own tag. The few that rotate the preview already hand over a portrait
    picture for a quarter-turn tag; that one is left alone."""
    if orientation >= 5 and img.height > img.width:
        return img
    return _turn(img, orientation)
