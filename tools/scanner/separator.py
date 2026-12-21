"""Cloudy separator sheet detector (D-200): which scanned pages are Cloudy's separator sheet.

Runs in the scanner OCR service (no network), in a child process per batch, so a fault in the decoder can only
cost that batch its separation (the worker then files the batch as one PDF, as before).

A page is a separator only when all of this holds; anything less is `document` (no code of ours) or `uncertain`
(something of ours, but not the whole proof), and one uncertain page keeps the whole batch together:
- at least two QR codes whose bytes are exactly `CLOUDY:SEPARATOR:V1`, error correction H;
- their size and positions fit the printed sheet (four codes at known places, one scale, one rotation);
- no other QR code on the page, and no ink outside the sheet's codes and instruction panel (dust aside).
Ordinary QR codes (Swiss QR-bills included) never equal the payload; other barcodes are ink outside the layout.

python3 separator.py <dpi> <page.jpg>...   prints one JSON object per page, in order (a JSON list).
"""

from __future__ import annotations

import cmath
import itertools
import json
import math
import sys
import time

import zxingcpp
from PIL import Image, ImageChops, ImageDraw

PAYLOAD = b"CLOUDY:SEPARATOR:V1"
PREFIX = b"CLOUDY:SEPARATOR"
# The printed sheet (A4 portrait, millimetres, origin top left); the same numbers as tools/separator/sheet.mjs.
PAGE_W, PAGE_H = 210.0, 297.0
CODE = 40.0  # each code with its quiet zone of 4 modules
MODULES = 25  # QR version 2 (the payload in alphanumeric mode, level H)
SYMBOL = CODE * MODULES / (MODULES + 8)  # 30.3 mm: the symbol without its quiet zone
ORIGINS = ((20.0, 20.0), (150.0, 20.0), (20.0, 237.0), (150.0, 237.0))  # top-left corner of each code area
CENTRES = tuple(complex(x + CODE / 2, y + CODE / 2) for x, y in ORIGINS)
PANEL = (25.0, 85.0, 185.0, 212.0)  # the instruction panel: left, top, right, bottom
# Acceptance limits (conservative: anything outside them keeps the batch together).
SIZE_SPREAD = 0.10  # the codes' sizes agree within 10 %
PRINT_SCALE = (0.85, 1.06)  # printed size against the original ("fit to page" prints at 94-97 %)
LAYOUT_SCALE = 0.08  # distances between codes agree with their size within 8 %
LAYOUT_RESIDUAL_MM = 3.0  # three or four codes: each centre within 3 mm of the sheet's
ANGLE_DEG = 15.0  # every code turned as the sheet is
MARGIN_MM = 3.0  # around the codes and the panel
EDGE_MM = 6.0  # scanner edge shadows are not ink
INK_CELL_MM = 5.0  # outside the layout the page is looked at in cells of 5 mm
INK_CELL_SHARE = 0.02  # a cell with more than 2 % dark pixels holds ink (dust specks stay below)
INK_CELLS = 2  # at most two such cells (a small stain); a word of writing covers more
TARGET_DPI = 150  # pages are read reduced to about this resolution first


def _load(path: str, dpi: int, full: bool) -> tuple[Image.Image, float]:
    im = Image.open(path)
    w0 = im.size[0]
    if not full:
        k = 1
        while dpi / (k * 2) >= TARGET_DPI * 0.99 and k < 8:
            k *= 2
        if k > 1:
            im.draft("L", (math.ceil(im.size[0] / k), math.ceil(im.size[1] / k)))
    im = im.convert("L")
    return im, dpi * im.size[0] / w0


def _corners(b) -> list[complex]:
    p = b.position
    return [complex(q.x, q.y) for q in (p.top_left, p.top_right, p.bottom_right, p.bottom_left)]


def _wrap(deg: float) -> float:
    return (deg + 180.0) % 360.0 - 180.0


def _fit(src: list[complex], dst: list[complex]) -> tuple[complex, complex, float]:
    """Similarity transform dst ≈ a·src + b (rotation and scale, no mirror); returns a, b, RMS residual."""
    ms, md = sum(src) / len(src), sum(dst) / len(dst)
    num = sum((d - md) * (s - ms).conjugate() for s, d in zip(src, dst, strict=True))
    den = sum(abs(s - ms) ** 2 for s in src)
    a = num / den
    b = md - a * ms
    rms = math.sqrt(sum(abs(a * s + b - d) ** 2 for s, d in zip(src, dst, strict=True)) / len(src))
    return a, b, rms


def _layout(codes: list) -> tuple[complex, complex] | str:
    """The sheet's placement on the image from the matching codes, or the reason it does not fit."""
    geo = []
    for b in codes:
        c = _corners(b)
        side = sum(abs(c[i] - c[(i + 1) % 4]) for i in range(4)) / 4
        angle = math.degrees(cmath.phase(c[1] - c[0]))
        geo.append((sum(c) / 4, side, angle))
    sides = sorted(g[1] for g in geo)
    median = sides[len(sides) // 2]
    if any(abs(g[1] / median - 1) > SIZE_SPREAD for g in geo):
        return "sizes differ"
    px_per_mm = median / SYMBOL
    best = None
    for slots in itertools.permutations(range(4), len(geo)):
        a, b, rms = _fit([CENTRES[i] for i in slots], [g[0] for g in geo])
        scale = abs(a)
        if abs(scale / px_per_mm - 1) > LAYOUT_SCALE:
            continue
        if len(geo) > 2 and rms / scale > LAYOUT_RESIDUAL_MM:
            continue
        turn = math.degrees(cmath.phase(a))
        if any(abs(_wrap(g[2] - turn)) > ANGLE_DEG for g in geo):
            continue
        cost = abs(scale / px_per_mm - 1) + rms / scale / 100
        if best is None or cost < best[0]:
            best = (cost, a, b)
    if best is None:
        return "layout does not match"
    return best[1], best[2]


def _ink(im: Image.Image, a: complex, b: complex, dpi: float) -> int:
    """Cells of 5 mm that hold ink outside the sheet's codes and panel (and the scanner's edges)."""
    mask = Image.new("L", im.size, 255)
    draw = ImageDraw.Draw(mask)

    def area(x0, y0, x1, y1):
        pts = [a * complex(x, y) + b for x, y in ((x0, y0), (x1, y0), (x1, y1), (x0, y1))]
        draw.polygon([(p.real, p.imag) for p in pts], fill=0)

    for x, y in ORIGINS:
        area(x - MARGIN_MM, y - MARGIN_MM, x + CODE + MARGIN_MM, y + CODE + MARGIN_MM)
    area(PANEL[0] - MARGIN_MM, PANEL[1] - MARGIN_MM, PANEL[2] + MARGIN_MM, PANEL[3] + MARGIN_MM)
    edge = round(EDGE_MM * dpi / 25.4)
    w, h = im.size
    draw.rectangle((0, 0, w, edge), fill=0)
    draw.rectangle((0, h - edge, w, h), fill=0)
    draw.rectangle((0, 0, edge, h), fill=0)
    draw.rectangle((w - edge, 0, w, h), fill=0)
    # The paper's own level (median of the area looked at), then dark = below 60 % of it.
    hist = im.histogram(mask=mask)
    total = sum(hist)
    if not total:
        return 1 << 30
    half, seen, paper = total / 2, 0, 255
    for level, count in enumerate(hist):
        seen += count
        if seen >= half:
            paper = level
            break
    limit = int(paper * 0.6)
    dark = ImageChops.multiply(im.point(lambda v: 255 if v < limit else 0), mask)
    cell = max(1, round(INK_CELL_MM * dpi / 25.4))
    cells = dark.resize((max(1, w // cell), max(1, h // cell)), Image.BOX)
    return sum(cells.histogram()[round(255 * INK_CELL_SHARE) + 1 :])


def _read(im: Image.Image) -> tuple[list, list, list, int]:
    exact, near, others, errors = [], [], [], 0
    for b in zxingcpp.read_barcodes(im, formats=zxingcpp.BarcodeFormat.QRCode, return_errors=True):
        if not b.valid:
            errors += 1
        elif b.bytes == PAYLOAD:
            exact.append(b)
        elif bytes(b.bytes).startswith(PREFIX) or PREFIX in bytes(b.bytes).upper():
            near.append(b)
        else:
            others.append(b)
    return exact, near, others, errors


def classify(path: str, dpi: int) -> dict:
    """One page: {"class": "separator" | "document" | "uncertain", "reason": ..., evidence}."""
    t0 = time.monotonic()
    out: dict = {"page": path.rsplit("/", 1)[-1]}
    try:
        im, eff = _load(path, dpi, full=False)
        exact, near, others, errors = _read(im)
        # A second, full-resolution reading only when the reduced one saw something of ours but not the
        # whole proof, or a QR code it could not decode.
        if (len(exact) < 4 and (exact or errors)) and eff < dpi * 0.99:
            im2, eff2 = _load(path, dpi, full=True)
            again = _read(im2)
            if len(again[0]) > len(exact):
                im, eff, (exact, near, others, errors) = im2, eff2, again
    except Exception as e:  # noqa: BLE001 - an unreadable page keeps the batch together
        return {**out, "class": "uncertain", "reason": f"unreadable page ({type(e).__name__})"}
    out.update(codes=len(exact), others=len(others), ms=round((time.monotonic() - t0) * 1000))

    def verdict(cls: str, reason: str, **kw) -> dict:
        return {**out, "class": cls, "reason": reason, **kw}

    if near:
        return verdict("uncertain", "a similar but different code")
    if not exact:
        return verdict("document", "no separator code")
    if others:
        return verdict("uncertain", "another QR code beside the separator code")
    if len(exact) < 2:
        return verdict("uncertain", "one separator code only")
    if any(b.ec_level != "H" for b in exact):
        return verdict("uncertain", "unexpected error correction")
    placed = _layout(exact)
    if isinstance(placed, str):
        return verdict("uncertain", placed)
    a, b = placed
    scale = abs(a) / (eff / 25.4)
    if not PRINT_SCALE[0] <= scale <= PRINT_SCALE[1]:
        return verdict("uncertain", "printed at a wrong size", scale=round(scale, 3))
    ink = _ink(im, a, b, eff)
    out.update(scale=round(scale, 3), turn=round(math.degrees(cmath.phase(a)), 1), ink=ink)
    out["ms"] = round((time.monotonic() - t0) * 1000)
    if ink > INK_CELLS:
        return verdict("uncertain", "content outside the separator layout")
    return verdict("separator", "separator sheet")


def main(argv: list[str]) -> int:
    dpi = int(argv[1])
    if not 50 <= dpi <= 1200:
        raise SystemExit("resolution out of range")
    json.dump([classify(p, dpi) for p in argv[2:]], sys.stdout)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
