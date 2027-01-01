"""Draws the tray icons next to this file. Run by hand after a change to the mark:

    python agent/internal/tray/icons/make.py

Needs Pillow. The mark is the folder of frontend/public/favicon.svg, redrawn with
thicker lines, because the original blurs at 16 pixels. Each state adds its own
shape in front of it, and everything has a light outline for dark taskbars.
"""

import struct
from pathlib import Path

from PIL import Image, ImageChops, ImageDraw, ImageFilter

SIZES = (16, 20, 24, 32, 48)
FINE = 16  # each pixel is drawn as FINE x FINE, then averaged

TAB, FOLDER = "#4338ca", "#6366f1"  # the colours of favicon.svg
LIGHT = "#ffffff"
GREEN, DARK, AMBER = "#15803d", "#1f2937", "#fbbf24"


class Canvas:
    """Takes coordinates on a 16 x 16 grid and moves them to whole pixels, so
    that straight edges stay sharp at every size."""

    def __init__(self, size):
        self.size = size
        self.image = Image.new("RGBA", (size * FINE, size * FINE))

    def snap(self, *grid):
        return [int(v * self.size / 16 + 0.5) * FINE for v in grid]

    def layer(self, colour, draw, outline=False):
        """Adds what draw paints on a mask, if asked with an outline around it."""
        mask = Image.new("L", self.image.size)
        draw(ImageDraw.Draw(mask))
        if outline:
            around = mask.filter(ImageFilter.MaxFilter(2 * self.snap(1)[0] + 1))
            self.image.paste(LIGHT, mask=around)
        self.image.paste(colour, mask=mask)

    def rect(self, left, top, right, bottom):
        left, top, right, bottom = self.snap(left, top, right, bottom)
        return left, top, right - 1, bottom - 1

    def points(self, *pairs):
        return [tuple(self.snap(x, y)) for x, y in pairs]

    def pixels(self):
        return self.image.resize((self.size, self.size), Image.Resampling.BOX)


def folder(c):
    tab, body = c.rect(1, 2, 7, 6), c.rect(1, 4, 15, 14)
    radius = c.size * FINE // 16

    def both(d):
        d.rounded_rectangle(tab, radius, fill=255)
        d.rounded_rectangle(body, radius, fill=255)

    c.layer(TAB, both, outline=True)
    c.layer(FOLDER, lambda d: d.rounded_rectangle(body, radius, fill=255))


def normal(c):
    """The magnifying glass of the mark."""
    unit = c.size * FINE / 16

    def glass(d):
        x, y, r = 8 * unit, 8.5 * unit, 3.5 * unit
        d.ellipse((x - r, y - r, x + r, y + r), outline=255, width=int(1.5 * unit))
        d.line((x + 2.2 * unit, y + 2.2 * unit, 13 * unit, 13.5 * unit), 255, int(2 * unit))

    c.layer(LIGHT, glass)


def scanning(c):
    """An arrow to the right."""
    shaft = (9, 12), (5, 12), (5, 9), (9, 9)
    head = (9, 6), (10, 6), (15, 10.5), (10, 15), (9, 15)
    arrow = c.points(*shaft, *head)
    c.layer(GREEN, lambda d: d.polygon(arrow, fill=255), outline=True)


def paused(c):
    """Two bars."""
    bars = c.rect(7, 7, 10, 15), c.rect(12, 7, 15, 15)
    c.layer(DARK, lambda d: [d.rectangle(bar, fill=255) for bar in bars], outline=True)


def attention(c):
    """A warning triangle."""
    triangle = c.points((9, 5), (10, 5), (15, 15), (4, 15))
    c.layer(AMBER, lambda d: d.polygon(triangle, fill=255), outline=True)
    # One pixel wide at 16, and at least two at every larger size.
    mark = c.rect(8.8, 8, 10.2, 12), c.rect(8.8, 12.8, 10.2, 14.2)
    c.layer(DARK, lambda d: [d.rectangle(part, fill=255) for part in mark])


def bitmap(image):
    """One ICO entry: header, colours and 1-bit mask, rows from bottom to top."""
    size = image.width
    flipped = image.transpose(Image.Transpose.FLIP_TOP_BOTTOM)
    colours = flipped.tobytes("raw", "BGRA")
    hidden = ImageChops.invert(flipped.getchannel("A")).point(lambda v: 255 if v > 127 else 0)
    row = (size + 31) // 32 * 4
    mask = hidden.convert("1", dither=Image.Dither.NONE).tobytes("raw", "1", row)
    header = struct.pack("<IiiHHIIiiII", 40, size, 2 * size, 1, 32, 0, 0, 0, 0, 0, 0)
    return header + colours + mask


def ico(images):
    entries = [bitmap(image) for image in images]
    offset = 6 + 16 * len(entries)
    head = struct.pack("<HHH", 0, 1, len(entries))
    for image, data in zip(images, entries, strict=True):
        head += struct.pack("<BBBBHHII", image.width, image.height, 0, 0, 1, 32, len(data), offset)
        offset += len(data)
    return head + b"".join(entries)


def main():
    for state in (normal, scanning, paused, attention):
        images = []
        for size in SIZES:
            canvas = Canvas(size)
            folder(canvas)
            state(canvas)
            images.append(canvas.pixels())
        Path(__file__).with_name(f"{state.__name__}.ico").write_bytes(ico(images))


if __name__ == "__main__":
    main()
