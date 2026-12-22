// Deterministic icon generator (built-in modules only). Writes:
//   src/app/icon.svg, src/app/apple-icon.png, src/app/favicon.ico (PNG-in-ICO), public/favicon-32.png
// Geometry: blue rounded square, white gateway arch, arrow passing through it.
import { deflateSync } from "node:zlib";
import { writeFileSync, mkdirSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { dirname, join } from "node:path";

const root = join(dirname(fileURLToPath(import.meta.url)), "..");
const ACCENT = [37, 99, 235]; // #2563eb

export const SVG = `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64"><rect width="64" height="64" rx="14" fill="#2563eb"/><g fill="none" stroke="#fff" stroke-width="5" stroke-linecap="round" stroke-linejoin="round"><path d="M17 50V30a15 15 0 0 1 30 0v20"/><path d="M9 40h38M39 32l8 8-8 8" stroke-width="4.5"/></g></svg>`;

// Geometry in 64-unit space as polylines with stroke widths.
function arc(cx, cy, r, a0, a1, n = 32) { const p = []; for (let i = 0; i <= n; i++) { const a = a0 + (a1 - a0) * i / n; p.push([cx + r * Math.cos(a), cy + r * Math.sin(a)]); } return p; }
const STROKES = [
  { w: 5, pts: [[17, 50], [17, 30], ...arc(32, 30, 15, Math.PI, 2 * Math.PI), [47, 50]] },
  { w: 4.5, pts: [[9, 40], [47, 40]] },
  { w: 4.5, pts: [[39, 32], [47, 40], [39, 48]] },
];
function dSeg(px, py, a, b) { const abx = b[0] - a[0], aby = b[1] - a[1]; const t = Math.max(0, Math.min(1, ((px - a[0]) * abx + (py - a[1]) * aby) / (abx * abx + aby * aby || 1))); return Math.hypot(px - (a[0] + t * abx), py - (a[1] + t * aby)); }
function strokeCov(x, y) { for (const s of STROKES) for (let i = 0; i < s.pts.length - 1; i++) if (dSeg(x, y, s.pts[i], s.pts[i + 1]) <= s.w / 2) return 1; return 0; }
function inRRect(x, y, r = 14) { if (x < 0 || y < 0 || x > 64 || y > 64) return 0; const cx = Math.min(Math.max(x, r), 64 - r), cy = Math.min(Math.max(y, r), 64 - r); return Math.hypot(x - cx, y - cy) <= r ? 1 : 0; }

function render(size, opaque) {
  const SS = 4, px = Buffer.alloc(size * size * 4), k = 64 / size;
  for (let j = 0; j < size; j++) for (let i = 0; i < size; i++) {
    let bg = 0, fg = 0;
    for (let sy = 0; sy < SS; sy++) for (let sx = 0; sx < SS; sx++) {
      const x = (i + (sx + .5) / SS) * k, y = (j + (sy + .5) / SS) * k;
      // apple icons are full-bleed squares (iOS rounds them itself)
      const inside = opaque ? 1 : inRRect(x, y);
      bg += inside; if (inside) fg += strokeCov(x, y);
    }
    const n = SS * SS, a = bg / n, f = fg / Math.max(bg, 1);
    const o = (j * size + i) * 4;
    for (let c = 0; c < 3; c++) px[o + c] = Math.round(ACCENT[c] * (1 - f) + 255 * f);
    px[o + 3] = Math.round(a * 255);
  }
  return px;
}
const crcT = (() => { const t = []; for (let n = 0; n < 256; n++) { let c = n; for (let k = 0; k < 8; k++) c = c & 1 ? 0xedb88320 ^ (c >>> 1) : c >>> 1; t.push(c >>> 0); } return t; })();
const crc = (b) => { let c = 0xffffffff; for (const x of b) c = crcT[(c ^ x) & 255] ^ (c >>> 8); return (c ^ 0xffffffff) >>> 0; };
function chunk(type, data) { const len = Buffer.alloc(4); len.writeUInt32BE(data.length); const td = Buffer.concat([Buffer.from(type), data]); const c = Buffer.alloc(4); c.writeUInt32BE(crc(td)); return Buffer.concat([len, td, c]); }
function png(size, opaque) {
  const px = render(size, opaque), raw = Buffer.alloc((size * 4 + 1) * size);
  for (let y = 0; y < size; y++) { raw[y * (size * 4 + 1)] = 0; px.copy(raw, y * (size * 4 + 1) + 1, y * size * 4, (y + 1) * size * 4); }
  const ihdr = Buffer.alloc(13); ihdr.writeUInt32BE(size, 0); ihdr.writeUInt32BE(size, 4); ihdr[8] = 8; ihdr[9] = 6;
  return Buffer.concat([Buffer.from([137, 80, 78, 71, 13, 10, 26, 10]), chunk("IHDR", ihdr), chunk("IDAT", deflateSync(raw, { level: 9 })), chunk("IEND", Buffer.alloc(0))]);
}
function ico(sizes) {
  const imgs = sizes.map((s) => png(s, false)), head = Buffer.alloc(6 + 16 * sizes.length);
  head.writeUInt16LE(1, 2); head.writeUInt16LE(sizes.length, 4);
  let off = head.length;
  sizes.forEach((s, i) => { const e = 6 + 16 * i; head[e] = s >= 256 ? 0 : s; head[e + 1] = head[e]; head.writeUInt16LE(1, e + 4); head.writeUInt16LE(32, e + 6); head.writeUInt32LE(imgs[i].length, e + 8); head.writeUInt32LE(off, e + 12); off += imgs[i].length; });
  return Buffer.concat([head, ...imgs]);
}
mkdirSync(join(root, "src/app"), { recursive: true });
writeFileSync(join(root, "src/app/icon.svg"), SVG + "\n");
writeFileSync(join(root, "src/app/apple-icon.png"), png(180, true));
writeFileSync(join(root, "src/app/favicon.ico"), ico([16, 32, 48]));
console.log("icons written");
