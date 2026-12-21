"""Cloudy scanner OCR service (D-183): JPEG pages to a searchable PDF, with no network.

Runs beside the scanner worker and shares only the spool: for each spool/ocr/<id>/request.json it assembles the
pages losslessly (img2pdf) and adds a text layer (OCRmyPDF and Tesseract, the languages the administrator chose),
then writes out.pdf and result.json. If OCR fails, the PDF without a text layer is delivered (the scan is never
lost). One document at a time, a waiting period when memory is short, bounded by time.

Separator sheets (D-200): for each spool/separate/<id>/request.json (v 2) the detector (separator.py) classifies
the feed's pages in a child process with a time limit; result.json lists one class per page, in order. A fault
or a timeout answers ok: false, and the worker then files the feed whole.

Manual duplex (D-202): a v 3 request also recognises the duplex sheet and returns page thumbnails (and, with
`compare`, each page's likeness to the first pass); an OCR request's `rotate` lists pages turned by 180° in the PDF
(the /Rotate entry: lossless) before OCR.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time

SPOOL = os.environ.get("CLOUDY_SCANNER_SPOOL", "/spool")
JOBS = int(os.environ.get("CLOUDY_SCANNER_OCR_JOBS", "2"))
MIN_MEM_MIB = int(os.environ.get("CLOUDY_SCANNER_OCR_MIN_MEM_MIB", "600"))
LANG = re.compile(r"^[a-z]{3}(\+[a-z]{3}){0,5}$")


def mem_available_mib() -> int:
    with open("/proc/meminfo", encoding="ascii") as f:
        for line in f:
            if line.startswith("MemAvailable:"):
                return int(line.split()[1]) // 1024
    return 0


def run(cmd: list[str], cwd: str, timeout: int) -> subprocess.CompletedProcess:
    env = {**os.environ, "OMP_THREAD_LIMIT": "1", "HOME": "/tmp"}
    return subprocess.run(
        cmd,
        check=False,
        cwd=cwd,
        capture_output=True,
        text=True,
        timeout=timeout,
        env=env,
    )


def process(work: str) -> None:
    with open(os.path.join(work, "request.json"), encoding="utf-8") as f:
        req = json.load(f)
    pages = sorted(p for p in os.listdir(work) if re.fullmatch(r"p\d{4}\.jpg", p))
    if not pages:
        return finish(work, {"ok": False, "error": "no pages"})
    res = int(req.get("resolution") or 300)
    langs = req.get("languages") or "eng"
    if not LANG.match(langs):
        langs = "eng"
    p = run(
        ["img2pdf", "--imgsize", f"{res}dpi", "-o", "raw.pdf", *pages],
        work,
        60 + 10 * len(pages),
    )
    if p.returncode != 0:
        return finish(
            work, {"ok": False, "error": "img2pdf: " + p.stderr.strip()[-200:]}
        )
    turn = req.get("rotate") or []
    if turn:
        if not all(isinstance(n, int) and 1 <= n <= len(pages) for n in turn):
            return finish(work, {"ok": False, "error": "bad rotate"})
        import pikepdf

        with pikepdf.open(os.path.join(work, "raw.pdf"), allow_overwriting_input=True) as pdf:
            for n in turn:
                pdf.pages[n - 1].rotate(180, relative=True)
            pdf.save(os.path.join(work, "raw.pdf"))
    t0 = time.time()
    p = run(
        ["ocrmypdf", "--quiet", "--output-type", "pdf", "--optimize", "0", "--rotate-pages",
         "--rotate-pages-threshold", "8", "--jobs", str(JOBS), "-l", langs, "raw.pdf", "ocr.pdf"],
        work, 300 + 90 * len(pages),
    )  # fmt: skip
    if p.returncode == 0 and os.path.exists(os.path.join(work, "ocr.pdf")):
        os.replace(os.path.join(work, "ocr.pdf"), os.path.join(work, "out.pdf"))
        ocr = f"ok {time.time() - t0:.0f}s"
    else:
        os.replace(os.path.join(work, "raw.pdf"), os.path.join(work, "out.pdf"))
        ocr = f"failed ({p.returncode})"
        print(
            f"{os.path.basename(work)}: OCR failed, PDF without a text layer: {p.stderr.strip()[-200:]}",
            flush=True,
        )
    for name in pages + ["raw.pdf"]:
        try:
            os.remove(os.path.join(work, name))
        except FileNotFoundError:
            pass
    finish(work, {"ok": True, "ocr": ocr, "pages": pdf_pages(os.path.join(work, "out.pdf"))})


def pdf_pages(path: str) -> int | None:
    """The PDF's page count, for the worker's page accounting (None if it cannot be read)."""
    try:
        import pikepdf

        with pikepdf.open(path) as pdf:
            return len(pdf.pages)
    except Exception:  # noqa: BLE001 - the worker treats an unknown count as a mismatch where it matters
        return None


def separate(work: str) -> None:
    """The feed's pages classified by the separator detector (D-200), in a child process with a time limit."""
    with open(os.path.join(work, "request.json"), encoding="utf-8") as f:
        req = json.load(f)
    pages = sorted(p for p in os.listdir(work) if re.fullmatch(r"p\d{4}\.jpg", p))
    res = int(req.get("resolution") or 300)
    if req.get("v") not in (2, 3) or not pages or not 50 <= res <= 1200:
        return finish(work, {"ok": False, "error": "bad request"})
    flags = []
    if req.get("v") == 3:
        flags += ["--duplex"] if req.get("duplex") else []
        flags += ["--thumbs"] if req.get("thumbs") else []
        if req.get("compare") == "fronts.json" and os.path.exists(os.path.join(work, "fronts.json")):
            flags += ["--compare", "fronts.json"]
    t0 = time.time()
    try:
        p = run([sys.executable, "/opt/cloudy/separator.py", *flags, str(res), *pages], work, 60 + 15 * len(pages))
        found = json.loads(p.stdout) if p.returncode == 0 else None
    except (subprocess.TimeoutExpired, ValueError):
        found = None
    for name in pages:
        try:
            os.remove(os.path.join(work, name))
        except FileNotFoundError:
            pass
    if not isinstance(found, list) or len(found) != len(pages):
        return finish(work, {"ok": False, "error": "detector failed"})
    counts = {c: sum(1 for x in found if x.get("class") == c) for c in ("separator", "duplex", "document", "uncertain")}
    finish(work, {"ok": True, "v": req.get("v"), "pages": found, "seconds": round(time.time() - t0, 1), "counts": counts})


def finish(work: str, result: dict) -> None:
    tmp = os.path.join(work, ".result.json")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(result, f)
    os.replace(tmp, os.path.join(work, "result.json"))
    print(
        f"{os.path.basename(work)}: {'done' if result.get('ok') else 'failed'} ({result.get('ocr') or result.get('counts') or result.get('error')})",
        flush=True,
    )


ALIVE_SECONDS = 20


def alive(root: str) -> None:
    """The service's heartbeat for the worker (and so the administration): the modification time of one file."""
    path = os.path.join(root, ".alive")
    try:
        with open(path, "a", encoding="ascii"):
            pass
        os.utime(path)
    except OSError:
        pass  # the spool not writable yet: the administration shows the OCR service as not running


def waiting(root: str) -> list[str]:
    try:
        return sorted(
            d for d in os.listdir(root)
            if os.path.exists(os.path.join(root, d, "request.json")) and not os.path.exists(os.path.join(root, d, "result.json"))
        )  # fmt: skip
    except FileNotFoundError:
        return []


def main() -> int:
    root = os.path.join(SPOOL, "ocr")
    sep_root = os.path.join(SPOOL, "separate")
    print("Cloudy scanner OCR service started", flush=True)
    last_alive = 0.0
    while True:
        if time.time() - last_alive >= ALIVE_SECONDS:
            alive(root)
            last_alive = time.time()
        # Separation first: it is short and decides what the OCR runs on.
        for d in waiting(sep_root):
            if mem_available_mib() < MIN_MEM_MIB:
                break
            try:
                separate(os.path.join(sep_root, d))
            except Exception as e:  # noqa: BLE001 - one bad feed must not stop the service
                finish(os.path.join(sep_root, d), {"ok": False, "error": f"{type(e).__name__}"})
        for d in waiting(root):
            if mem_available_mib() < MIN_MEM_MIB:
                break  # wait for memory (the worker keeps the pages)
            try:
                process(os.path.join(root, d))
            except subprocess.TimeoutExpired:
                finish(os.path.join(root, d), {"ok": False, "error": "timeout"})
            except Exception as e:  # noqa: BLE001 - one bad document must not stop the service
                finish(
                    os.path.join(root, d), {"ok": False, "error": f"{type(e).__name__}"}
                )
        time.sleep(2)


if __name__ == "__main__":
    sys.exit(main())
