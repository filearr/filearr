// public/icon-maskable-512.png (P10 ruling 10): 512x512, full-bleed light
// surface, and the glyph wholly inside the maskable safe zone (a centred
// circle of radius 40%). Decodes the PNG with node:zlib (8-bit RGB/RGBA,
// non-interlaced: what the generator writes).

import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import { inflateSync } from "node:zlib";

import { THEME_COLOR } from "../src/lib/themeMode.ts";

function decode(buf: Buffer): { w: number; h: number; px: (x: number, y: number) => number[] } {
  let off = 8;
  let w = 0, h = 0, ch = 0;
  const idat: Buffer[] = [];
  while (off < buf.length) {
    const len = buf.readUInt32BE(off);
    const type = buf.toString("ascii", off + 4, off + 8);
    const data = buf.subarray(off + 8, off + 8 + len);
    if (type === "IHDR") {
      w = data.readUInt32BE(0);
      h = data.readUInt32BE(4);
      assert.equal(data[8], 8, "bit depth");
      assert.equal(data[12], 0, "non-interlaced");
      ch = ({ 2: 3, 6: 4 } as Record<number, number>)[data[9]];
      assert.ok(ch, "colour type RGB or RGBA");
    } else if (type === "IDAT") idat.push(data);
    off += 12 + len;
  }
  const raw = inflateSync(Buffer.concat(idat));
  const stride = w * ch;
  const out = Buffer.alloc(h * stride);
  for (let y = 0; y < h; y++) {
    const f = raw[y * (stride + 1)];
    for (let i = 0; i < stride; i++) {
      const x = raw[y * (stride + 1) + 1 + i];
      const a = i >= ch ? out[y * stride + i - ch] : 0;
      const b = y > 0 ? out[(y - 1) * stride + i] : 0;
      const c = y > 0 && i >= ch ? out[(y - 1) * stride + i - ch] : 0;
      const p = a + b - c;
      const pa = Math.abs(p - a), pb = Math.abs(p - b), pc = Math.abs(p - c);
      const pred = [0, a, b, (a + b) >> 1, pa <= pb && pa <= pc ? a : pb <= pc ? b : c][f];
      out[y * stride + i] = (x + pred) & 0xff;
    }
  }
  return { w, h, px: (x, y) => [...out.subarray(y * stride + x * ch, y * stride + x * ch + 3)] };
}

test("maskable icon: 512x512, light surface outside the 80% safe zone, glyph inside it", () => {
  const { w, h, px } = decode(readFileSync(new URL("../public/icon-maskable-512.png", import.meta.url)));
  assert.deepEqual([w, h], [512, 512]);
  const bg = [1, 3, 5].map((i) => parseInt(THEME_COLOR.light.slice(i, i + 2), 16));
  let glyph = 0;
  for (let y = 0; y < h; y++) {
    for (let x = 0; x < w; x++) {
      const r = Math.hypot(x + 0.5 - w / 2, y + 0.5 - h / 2);
      const p = px(x, y);
      if (r > 0.4 * w) assert.deepEqual(p, bg, `pixel ${x},${y} outside the safe zone`);
      else if (p.some((v, i) => v !== bg[i])) glyph++;
    }
  }
  assert.ok(glyph > 0.2 * w * h, "the glyph fills a good part of the safe zone");
});
