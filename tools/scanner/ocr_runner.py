"""Cloudy scanner OCR service (D-183): JPEG pages to a searchable PDF, with no network.

Runs beside the scanner worker and shares only the spool: for each spool/ocr/<id>/request.json it assembles the
pages losslessly (img2pdf) and adds a text layer (OCRmyPDF and Tesseract, the languages the administrator chose),
then writes out.pdf and result.json. If OCR fails, the PDF without a text layer is delivered (the scan is never
lost). One document at a time, a waiting period when memory is short, bounded by time.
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
    finish(work, {"ok": True, "ocr": ocr})


def finish(work: str, result: dict) -> None:
    tmp = os.path.join(work, ".result.json")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(result, f)
    os.replace(tmp, os.path.join(work, "result.json"))
    print(
        f"{os.path.basename(work)}: {'done' if result.get('ok') else 'failed'} ({result.get('ocr') or result.get('error')})",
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


def main() -> int:
    root = os.path.join(SPOOL, "ocr")
    print("Cloudy scanner OCR service started", flush=True)
    last_alive = 0.0
    while True:
        if time.time() - last_alive >= ALIVE_SECONDS:
            alive(root)
            last_alive = time.time()
        try:
            waiting = sorted(
                d for d in os.listdir(root)
                if os.path.exists(os.path.join(root, d, "request.json")) and not os.path.exists(os.path.join(root, d, "result.json"))
            )  # fmt: skip
        except FileNotFoundError:
            waiting = []
        for d in waiting:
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
