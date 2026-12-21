"""Cloudy control sheet detector (D-200, D-202): which scanned pages are Cloudy's separator or duplex sheet.

Runs in the scanner OCR service (no network), in a child process per batch, so a fault in the decoder can only
cost that batch its separation (the worker then files the batch as one PDF, as before).

A page is a separator only when all of this holds; anything less is `document` (no code of ours) or `uncertain`
(something of ours, but not the whole proof), and one uncertain page keeps the whole batch together:
- at least two QR codes whose bytes are exactly `CLOUDY:SEPARATOR:V1`, error correction H;
- their size and positions fit the printed sheet (four codes at known places, one scale, one rotation);
- no other QR code on the page, and no ink outside the sheet's codes and instruction panel (dust aside).
Ordinary QR codes (Swiss QR-bills included) never equal the payload; other barcodes are ink outside the layout.

Manual duplex (D-202): with `--duplex` the duplex control sheet (`CLOUDY:DUPLEX:V1`, the same four-code layout with
a taller instruction panel) is recognised as class `duplex` under the same rules; a page carrying both payloads is
`uncertain`. Without it a duplex code is an ordinary QR code, as in 1.2.0. `--thumbs` adds a small grey thumbnail and
a blank flag per page, and `--compare FILE` (JSON {"thumbs": [...]} of the first pass) scores each page against the
first pass's pages (normalised correlation, upright and turned), so the worker can tell the same sides scanned
twice. Calibration pages (`CLOUDY:CALIBRATION:V1:<n>`) report their number and how they are turned.

python3 separator.py [--duplex] [--thumbs] [--compare FILE] <dpi> <page.jpg>...
    prints one JSON object per page, in order (a JSON list).
"""

from __future__ import annotations

import cmath
import itertools
import json
import base64
import math
import re
import sys
import time

import zxingcpp
from PIL import Image, ImageChops, ImageDraw, ImageFilter

PAYLOAD = b"CLOUDY:SEPARATOR:V1"
DUPLEX = b"CLOUDY:DUPLEX:V1"  # the manual duplex control sheet (D-202)
PREFIXES = (b"CLOUDY:SEPARATOR", b"CLOUDY:DUPLEX")  # a code that resembles one of ours is never ignored
CALIBRATION = re.compile(rb"CLOUDY:CALIBRATION:V1:([1-9][0-9]?)")  # a numbered page of the duplex calibration set
# The printed sheet (A4 portrait, millimetres, origin top left); the same numbers as tools/separator/sheet.mjs.
PAGE_W, PAGE_H = 210.0, 297.0
CODE = 40.0  # each code with its quiet zone of 4 modules
MODULES = 25  # QR version 2 (the payload in alphanumeric mode, level H)
SYMBOL = CODE * MODULES / (MODULES + 8)  # 30.3 mm: the symbol without its quiet zone
ORIGINS = ((20.0, 20.0), (150.0, 20.0), (20.0, 237.0), (150.0, 237.0))  # top-left corner of each code area
CENTRES = tuple(complex(x + CODE / 2, y + CODE / 2) for x, y in ORIGINS)
PANEL = (25.0, 85.0, 185.0, 212.0)  # the separator's instruction panel: left, top, right, bottom
PANEL_DUPLEX = (25.0, 66.0, 185.0, 231.0)  # the duplex sheet's taller panel (three languages, warnings)
PANELS = {PAYLOAD: PANEL, DUPLEX: PANEL_DUPLEX}
KINDS = {PAYLOAD: "separator", DUPLEX: "duplex"}
THUMB = (160, 226)  # the same-side check's thumbnail (about 1.3 mm per pixel on A4)
BLANK_SHARE = 0.0003  # a page with less dark area than this is blank (for the same-side check only)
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


def _ink(im: Image.Image, a: complex, b: complex, dpi: float, panel=PANEL) -> int:
    """Cells of 5 mm that hold ink outside the sheet's codes and panel (and the scanner's edges)."""
    mask = Image.new("L", im.size, 255)
    draw = ImageDraw.Draw(mask)

    def area(x0, y0, x1, y1):
        pts = [a * complex(x, y) + b for x, y in ((x0, y0), (x1, y0), (x1, y1), (x0, y1))]
        draw.polygon([(p.real, p.imag) for p in pts], fill=0)

    for x, y in ORIGINS:
        area(x - MARGIN_MM, y - MARGIN_MM, x + CODE + MARGIN_MM, y + CODE + MARGIN_MM)
    area(panel[0] - MARGIN_MM, panel[1] - MARGIN_MM, panel[2] + MARGIN_MM, panel[3] + MARGIN_MM)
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


def _read(im: Image.Image, duplex: bool) -> tuple[dict, list, list, int]:
    """QR codes on the page: exact control codes by payload, near misses, every other code, decode errors."""
    exact: dict[bytes, list] = {PAYLOAD: [], DUPLEX: []}
    near, others, errors = [], [], 0
    for b in zxingcpp.read_barcodes(im, formats=zxingcpp.BarcodeFormat.QRCode, return_errors=True):
        raw = bytes(b.bytes) if b.valid else b""
        if not b.valid:
            errors += 1
        elif raw == PAYLOAD or (duplex and raw == DUPLEX):
            exact[raw].append(b)
        elif raw == DUPLEX:
            others.append(b)  # duplex not asked for (1.2.0 behaviour): an ordinary code
        elif any(raw.startswith(p) or p in raw.upper() for p in PREFIXES[: 2 if duplex else 1]):
            near.append(b)
        else:
            others.append(b)
    return exact, near, others, errors


def _turn(b) -> float:
    c = _corners(b)
    return math.degrees(cmath.phase(c[1] - c[0]))


def _calibration(others: list) -> dict:
    """The calibration page's number and turn (degrees), when it carries exactly one number."""
    found = {}
    for b in others:
        m = CALIBRATION.fullmatch(bytes(b.bytes))
        if m:
            found.setdefault(int(m.group(1)), []).append(_turn(b))
    if len(found) != 1:
        return {}
    (n, turns), = found.items()
    return {"calib": n, "calib_turn": round(sorted(turns)[len(turns) // 2], 1)}


def _thumb(im: Image.Image, dpi: float) -> tuple[bytes, bool]:
    """A small grey thumbnail without the scanner's edges, and whether the page is blank."""
    edge = round(EDGE_MM * dpi / 25.4)
    w, h = im.size
    inner = im.crop((edge, edge, max(edge + 1, w - edge), max(edge + 1, h - edge)))
    hist = inner.histogram()
    total = sum(hist) or 1
    seen, paper = 0, 255
    for level, count in enumerate(hist):
        seen += count
        if seen >= total / 2:
            paper = level
            break
    dark = sum(hist[: int(paper * 0.6)]) / total
    small = inner.resize(THUMB, Image.BOX).filter(ImageFilter.GaussianBlur(1.0))
    return small.tobytes(), dark < BLANK_SHARE


def _shift(a, b):
    """The translation of b against a (phase correlation), at most 8 pixels each way."""
    import numpy as np

    fa, fb = np.fft.rfft2(a), np.fft.rfft2(b)
    r = fa * np.conj(fb)
    r /= np.abs(r) + 1e-9
    c = np.fft.irfft2(r, s=a.shape)
    h, w = a.shape
    c = np.roll(np.roll(c, 8, 0), 8, 1)[:17, :17]
    dy, dx = np.unravel_index(int(np.argmax(c)), c.shape)
    return dy - 8, dx - 8


def _tiles(a, b) -> float:
    """Median correlation over the inked tiles of a, each tile allowed two pixels of local shift (skew)."""
    import numpy as np

    dy, dx = _shift(a, b)
    b = np.roll(np.roll(b, dy, 0), dx, 1)
    h, w = a.shape
    m, rows, cols = 10, 5, 4
    th, tw = (h - 2 * m) // rows, (w - 2 * m) // cols
    scores = []
    for i in range(rows):
        for j in range(cols):
            y, x = m + i * th, m + j * tw
            ta = a[y : y + th, x : x + tw]
            ta = ta - ta.mean()
            na = float(np.sqrt((ta * ta).sum()))
            if na < 4.0 * np.sqrt(ta.size):  # a nearly empty tile says nothing
                continue
            best = -1.0
            for sy in (-2, -1, 0, 1, 2):
                for sx in (-2, -1, 0, 1, 2):
                    tb = b[y + sy : y + sy + th, x + sx : x + sx + tw]
                    tb = tb - tb.mean()
                    nb = float(np.sqrt((tb * tb).sum())) or 1.0
                    best = max(best, float((ta * tb).sum()) / (na * nb))
            scores.append(best)
    if len(scores) < 3:
        return -1.0
    return float(np.median(scores))


def same_side(thumb: bytes, fronts: list[bytes]) -> tuple[float, float | None]:
    """How surely a page is one of the first pass's pages scanned again (upright or turned): the first pass's pages
    most like it overall are aligned and compared tile by tile. Returns the best median tile correlation and the
    best one with any other first-pass page (None with a single page): a page scanned again matches one page
    clearly better than the others, while pages of one template resemble all of them alike."""
    import numpy as np

    w, h = THUMB
    a = np.frombuffer(thumb, np.uint8).reshape(h, w).astype(np.float32)
    coarse = a[::4, ::4] - a[::4, ::4].mean()
    na = float(np.sqrt((coarse * coarse).sum())) or 1.0
    ranked = []
    for k, f in enumerate(fronts):
        b0 = np.frombuffer(f, np.uint8).reshape(h, w).astype(np.float32)
        for b in (b0, b0[::-1, ::-1]):
            cb = b[::4, ::4] - b[::4, ::4].mean()
            nb = float(np.sqrt((cb * cb).sum())) or 1.0
            ranked.append((float((coarse * cb).sum()) / (na * nb), k, b))
    ranked.sort(key=lambda x: -x[0])
    per: dict[int, float] = {}
    for _, k, b in ranked[:6]:
        per[k] = max(per.get(k, -1.0), _tiles(a, b))
    scores = sorted(per.values(), reverse=True)
    if not scores:
        return 0.0, None
    return scores[0], (scores[1] if len(scores) > 1 else (None if len(fronts) < 2 else -1.0))


def classify(path: str, dpi: int, duplex: bool = False, thumbs: bool = False,
             fronts: list[bytes] | None = None) -> dict:  # fmt: skip
    """One page: {"class": "separator" | "duplex" | "document" | "uncertain", "reason": ..., evidence}."""
    t0 = time.monotonic()
    out: dict = {"page": path.rsplit("/", 1)[-1]}
    try:
        im, eff = _load(path, dpi, full=False)
        exact, near, others, errors = _read(im, duplex)
        mine = max(len(exact[PAYLOAD]), len(exact[DUPLEX]))
        # A second, full-resolution reading only when the reduced one saw something of ours but not the
        # whole proof, or a QR code it could not decode.
        if (mine < 4 and (mine or errors)) and eff < dpi * 0.99:
            im2, eff2 = _load(path, dpi, full=True)
            again = _read(im2, duplex)
            if max(len(again[0][PAYLOAD]), len(again[0][DUPLEX])) > mine:
                im, eff, (exact, near, others, errors) = im2, eff2, again
        if thumbs or fronts is not None:
            thumb, blank = _thumb(im, eff)
            out["blank"] = blank
            if thumbs:
                out["thumb"] = base64.b64encode(thumb).decode()
            if fronts is not None and not blank:
                best, other = same_side(thumb, fronts) if fronts else (0.0, None)
                out["same"] = round(best, 3)
                out["same2"] = None if other is None else round(other, 3)
    except Exception as e:  # noqa: BLE001 - an unreadable page keeps the batch together
        return {**out, "class": "uncertain", "reason": f"unreadable page ({type(e).__name__})"}
    out.update(_calibration(others))
    kinds = [k for k in (PAYLOAD, DUPLEX) if exact[k]]
    found = exact[kinds[0]] if kinds else []
    out.update(codes=len(found), others=len(others), ms=round((time.monotonic() - t0) * 1000))

    def verdict(cls: str, reason: str, **kw) -> dict:
        return {**out, "class": cls, "reason": reason, **kw}

    if near:
        return verdict("uncertain", "a similar but different code")
    if len(kinds) > 1:
        return verdict("uncertain", "conflicting control codes")
    if not found:
        return verdict("document", "no separator code")
    if others:
        return verdict("uncertain", "another QR code beside the separator code")
    if len(found) < 2:
        return verdict("uncertain", "one separator code only")
    if any(b.ec_level != "H" for b in found):
        return verdict("uncertain", "unexpected error correction")
    placed = _layout(found)
    if isinstance(placed, str):
        return verdict("uncertain", placed)
    a, b = placed
    scale = abs(a) / (eff / 25.4)
    if not PRINT_SCALE[0] <= scale <= PRINT_SCALE[1]:
        return verdict("uncertain", "printed at a wrong size", scale=round(scale, 3))
    ink = _ink(im, a, b, eff, PANELS[kinds[0]])
    out.update(scale=round(scale, 3), turn=round(math.degrees(cmath.phase(a)), 1), ink=ink)
    out["ms"] = round((time.monotonic() - t0) * 1000)
    if ink > INK_CELLS:
        return verdict("uncertain", "content outside the separator layout")
    return verdict(KINDS[kinds[0]], "separator sheet" if kinds[0] == PAYLOAD else "duplex sheet")


def main(argv: list[str]) -> int:
    args, duplex, thumbs, fronts = list(argv[1:]), False, False, None
    while args and args[0].startswith("--"):
        flag = args.pop(0)
        if flag == "--duplex":
            duplex = True
        elif flag == "--thumbs":
            thumbs = True
        elif flag == "--compare":
            with open(args.pop(0), encoding="utf-8") as f:
                fronts = [base64.b64decode(t) for t in json.load(f)["thumbs"]][:500]
        else:
            raise SystemExit("unknown option")
    dpi = int(args[0])
    if not 50 <= dpi <= 1200:
        raise SystemExit("resolution out of range")
    json.dump([classify(p, dpi, duplex, thumbs, fronts) for p in args[1:]], sys.stdout)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
