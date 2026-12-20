"""cloudy-ocr: text in photos for Cloudy Lens, on the home server.

PaddleOCR's PP-OCRv5 models (Apache-2.0), as exported to ONNX by RapidOCR (Apache-2.0), run through
RapidOCR on ONNX Runtime (CPU): text detection on the upright preview, text-line orientation (lines
upside down are turned), and recognition with the Latin model (English, French and other Latin scripts).
Each line is also read with the Arabic model, which wins when it reads mostly Arabic letters with a score
at least as good (within 0.1): measured on a synthetic benchmark, this finds 93 % of the words of mixed
Arabic and Latin lines against 60 % with the Latin model alone (docs/implementation/LENS.md).

The models live in a child process at low CPU priority, started on demand and stopped after
`idle_unload` seconds, so their memory goes back to the system. Text is sent to Core only; it is never
logged.

Memory (measured with tests/perf/ocr_bench.py): text detection enlarges a picture until its shorter side is
736 px, so its working memory follows the enlarged area (about 160 MB per million pixels). A preview is at
most 1920 px, which keeps ordinary photos, documents and screenshots near 0.5-0.75 GB; but a tall page (a
scrolling screenshot, a receipt) is enlarged far beyond that: a 1:10 page reached 1.04 GB and stopped the
worker at its 1.1 GB limit. Such pages are read in overlapping tiles, each at the same scale as before (the
same small text stays readable), so no pass works on more than DET_PIXELS. If the model process still dies,
the worker reports that photo as a failure to retry (Core gives up after 3 attempts and lists it in
Administration), starts the models again and goes on with the next photo.
"""

from __future__ import annotations

import json
import os
import re
import signal
import sys
import threading
import time
import urllib.error

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import cloudy_faces as base

MODELS = os.environ.get("CLOUDY_OCR_MODELS", "/models/ocr-ppocrv5")
WORKER = os.environ.get("HOSTNAME", "ocr")[:64]
VERSION = "1.3"
# Job contract with Core (cloudy_core/storage/workers.py). 3: a Smart Scan job may name a PDF page rendered by
# the office worker (`image`, under derived/.scanpages/, D-194), read instead of the item's preview.
CONTRACT = 3
TASKS = ("ocr",)
ARABIC = re.compile("[؀-ۿ]")
PAGE_IMAGE = re.compile(r"\.scanpages/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}/page-[1-8]\.png")
DET_SIDE = 736  # RapidOCR's detection enlarges the shorter side to this (Det.limit_side_len, limit_type min)
DET_PIXELS = 3_600_000  # largest enlarged area read in one pass (3.2 MP measured at 0.67 GB, 5.6 MP at 1.04 GB)
TILE_PIXELS = 1_800_000  # enlarged area of one band of a taller page (about 0.5-0.6 GB)
TILE_OVERLAP = 0.5  # overlap between tiles, in widths of the page: lines are lower than half the width


def log(event: str, **fields) -> None:
    base.log(event, **fields)


# --- models (inside the child process) -----------------------------------------------------------------


class Reader:
    def __init__(self, threads: int, arabic: bool) -> None:
        from rapidocr import LangRec, ModelType, OCRVersion, RapidOCR

        def engine(rec: str, lang):
            return RapidOCR(
                params={
                    "Global.log_level": "error",
                    "Global.use_cls": True,
                    "Det.model_path": f"{MODELS}/det.onnx",
                    "Det.ocr_version": OCRVersion.PPOCRV5,
                    "Det.model_type": ModelType.MOBILE,
                    "Cls.model_path": f"{MODELS}/cls.onnx",
                    "Cls.ocr_version": OCRVersion.PPOCRV5,
                    "Rec.model_path": f"{MODELS}/{rec}",
                    "Rec.ocr_version": OCRVersion.PPOCRV5,
                    "Rec.model_type": ModelType.MOBILE,
                    "Rec.lang_type": lang,
                    "EngineConfig.onnxruntime.intra_op_num_threads": threads,
                    "EngineConfig.onnxruntime.inter_op_num_threads": 1,
                }
            )

        self.latin = engine("rec_latin.onnx", LangRec.LATIN)
        self.arabic = engine("rec_arabic.onnx", LangRec.ARABIC) if arabic else None

    @staticmethod
    def _crop(img, box):
        import cv2
        import numpy as np

        box = np.array(box, dtype=np.float32)
        w = int(max(np.linalg.norm(box[0] - box[1]), np.linalg.norm(box[2] - box[3])))
        h = int(max(np.linalg.norm(box[0] - box[3]), np.linalg.norm(box[1] - box[2])))
        if w < 2 or h < 2:
            return None
        m = cv2.getPerspectiveTransform(
            box, np.float32([[0, 0], [w, 0], [w, h], [0, h]])
        )
        crop = cv2.warpPerspective(img, m, (w, h), borderMode=cv2.BORDER_REPLICATE)
        return np.ascontiguousarray(np.rot90(crop)) if h >= 1.5 * w else crop

    def read(self, path: str, min_score: float) -> list[dict]:
        import numpy as np
        from PIL import Image

        with Image.open(path) as im:
            img = np.asarray(im.convert("RGB"))
        height, width = img.shape[:2]
        found = []
        for top, bottom, keep_from, keep_to in tiles(width, height):
            result = self.latin(img[top:bottom] if (top, bottom) != (0, height) else img)
            if result.boxes is None:
                continue
            for box, text, score in zip(
                result.boxes, result.txts, result.scores, strict=False
            ):
                box = [[float(x), float(y) + top] for x, y in box]
                middle = sum(y for _, y in box) / 4
                if keep_from <= middle < keep_to:  # a line in an overlap is kept by one tile only
                    found.append((box, text, score))
            del result
        lines = []
        for box, text, score in found:
            text, score = str(text), float(score)
            if self.arabic is not None:
                crop = self._crop(img, box)
                if crop is not None:
                    other = self.arabic(
                        crop, use_det=False, use_cls=False, use_rec=True
                    )
                    if other.txts:
                        candidate, cscore = str(other.txts[0]), float(other.scores[0])
                        letters = len(ARABIC.findall(candidate))
                        if (
                            letters >= 0.5 * max(1, len(candidate.replace(" ", "")))
                            and cscore >= score - 0.1
                        ):
                            text, score = candidate, cscore
            if score < min_score or not text.strip():
                continue
            points = [
                round(float(v) / (width if i % 2 == 0 else height), 4)
                for p in box
                for i, v in enumerate(p)
            ]
            lines.append(
                {"text": text.strip(), "score": round(score, 3), "box": points}
            )
        return lines


def tiles(width: int, height: int) -> list[tuple[int, int, int, int]]:
    """Horizontal bands of the picture read one at a time: (top, bottom, keep_from, keep_to) in pixels.
    One band unless detection would enlarge the picture beyond DET_PIXELS; then bands that fit, overlapping by half
    the width, and each line belongs to the band whose own part (up to the middle of the overlaps) holds
    its centre. Wide pictures need none: RapidOCR pads them so their enlargement stays bounded."""
    scale = max(1.0, DET_SIDE / max(1, min(width, height)))
    if scale == 1.0 or width * height * scale * scale <= DET_PIXELS or height <= width:
        return [(0, height, 0, height)]
    band = max(width, int(TILE_PIXELS / (scale * scale * width)))
    overlap = min(int(width * TILE_OVERLAP), band // 3)
    step = band - overlap
    tops = list(range(0, max(1, height - band) + 1, step))
    if tops[-1] + band < height:
        tops.append(height - band)
    out = []
    for i, top in enumerate(tops):
        bottom = min(height, top + band)
        keep_from = 0 if i == 0 else (top + min(bottom, tops[i - 1] + band)) // 2
        keep_to = height if i == len(tops) - 1 else (tops[i + 1] + bottom) // 2
        out.append((top, bottom, keep_from, keep_to))
    return out


def _release_memory() -> None:
    """Hands freed heap back to the system after a picture (glibc keeps it otherwise)."""
    try:
        import ctypes

        ctypes.CDLL("libc.so.6").malloc_trim(0)
    except (OSError, AttributeError):
        pass


def _child_main(conn, threads: int, arabic: bool) -> None:
    try:
        os.nice(10)  # below everything else on the server
    except OSError:
        pass
    reader = Reader(threads, arabic)
    conn.send(("ready", None))
    while True:
        try:
            item = conn.recv()
        except EOFError:
            return
        if item is None:
            return
        path, min_score = item
        try:
            conn.send(("ok", reader.read(path, min_score)))
        except FileNotFoundError as e:
            conn.send(("missing", str(e)[:300]))
        except OSError as e:
            conn.send(("transient" if base.transient(e) else "error", f"{type(e).__name__}: {e}"[:300]))
        except Exception as e:  # noqa: BLE001 - one bad image must not stop the worker
            conn.send(("error", f"{type(e).__name__}: {e}"[:300]))
        _release_memory()


class StorageError(Exception):
    """The disk failed to read the preview for now (base.transient): the photo is retried."""


class ReaderStopped(Exception):
    """The model process ended while reading (killed for memory, crashed): the photo may be retried."""


class Child:
    """The models in their own process: started on demand, stopped when idle (the memory returns)."""

    def __init__(self) -> None:
        self.proc = self.conn = None
        self.key: tuple = ()
        self.last_used = 0.0
        self.peak_rss = 0
        self.crashes = 0

    @property
    def loaded(self) -> bool:
        return self.proc is not None and self.proc.is_alive()

    def _start(self, threads: int, arabic: bool) -> None:
        if self.loaded and self.key == (threads, arabic):
            return
        self.stop()
        import multiprocessing as mp

        ctx = mp.get_context("spawn")
        parent, child = ctx.Pipe()
        self.proc = ctx.Process(
            target=_child_main, args=(child, threads, arabic), daemon=True
        )
        started = time.monotonic()
        self.proc.start()
        child.close()
        self.conn, self.key = parent, (threads, arabic)
        if not parent.poll(120) or parent.recv()[0] != "ready":
            self.kill()
            raise RuntimeError("OCR models did not load")
        self.last_used = time.monotonic()
        log("model_loaded", ms=round((time.monotonic() - started) * 1000))

    def kill(self) -> None:
        if self.proc is not None:
            self.proc.kill()
            self.proc.join(5)
        self.proc = self.conn = None
        self.key = ()

    def stop(self) -> None:
        if self.proc is None:
            return
        try:
            self.conn.send(None)
        except (OSError, EOFError):
            pass
        self.proc.join(5)
        if self.proc.is_alive():
            self.proc.kill()
            self.proc.join(5)
        self.proc = self.conn = None
        self.key = ()
        log("model_unloaded")

    def stop_if_idle(self, idle: float) -> None:
        if self.loaded and time.monotonic() - self.last_used > idle:
            self.stop()

    def read(self, path: str, config: dict) -> list[dict]:
        self._start(int(config.get("threads", 2)), bool(config.get("arabic", True)))
        try:
            self.conn.send((path, float(config.get("min_score", 0.6))))
            if not self.conn.poll(180):
                self.kill()
                raise TimeoutError("OCR took too long")
            kind, value = self.conn.recv()
        except (EOFError, OSError) as e:
            # The process is gone (the kernel stops it when the container runs out of memory): start it
            # again for the next photo; this one is retried, a bounded number of times, by Core.
            code = None
            if self.proc is not None:
                self.proc.join(2)  # reap it, so its exit code (-9 when the kernel stopped it) is known
                code = self.proc.exitcode
            self.kill()
            self.crashes += 1
            log("reader_stopped", exit=code, crashes=self.crashes)
            raise ReaderStopped(
                f"the OCR reader stopped while reading (exit {code})"
            ) from e
        self.last_used = time.monotonic()
        self.peak_rss = max(self.peak_rss, base._rss(self.proc.pid))
        if kind == "missing":
            raise FileNotFoundError(value)
        if kind == "transient":
            raise StorageError(value)
        if kind == "error":
            raise RuntimeError(value)
        return value


class Stats:
    def __init__(self, child: Child) -> None:
        self.child = child
        self.started = time.time()
        self.assets = self.failed = self.with_text = 0
        self.busy_ms = self.last_ms = 0.0

    def snapshot(self) -> dict:
        import resource

        own = resource.getrusage(resource.RUSAGE_SELF)
        rss = base._rss(os.getpid()) + (
            base._rss(self.child.proc.pid) if self.child.loaded else 0
        )
        return {
            "version": VERSION,
            "worker": WORKER,
            "uptime": round(time.time() - self.started),
            "rss": rss,
            "peak_rss": max(own.ru_maxrss * 1024, self.child.peak_rss),
            "cpu_seconds": round(
                base._cpu(os.getpid())
                + (base._cpu(self.child.proc.pid) if self.child.loaded else 0),
                1,
            ),
            "assets": self.assets,
            "failed": self.failed,
            "with_text": self.with_text,
            "avg_ms": round(self.busy_ms / self.assets) if self.assets else None,
            "last_ms": round(self.last_ms),
            "loaded": self.child.loaded,
            "reader_restarts": self.child.crashes,
        }


STOP = {"now": False}  # set by SIGTERM


def serve(once: bool = False) -> None:
    child = Child()
    try:
        _serve(child, once)
    finally:
        child.stop()  # never leaves a model process behind, whatever ended the loop


def _serve(child: "Child", once: bool) -> None:
    stats = Stats(child)
    stop = STOP
    config: dict = {"idle_unload": 300}
    while not stop["now"]:
        try:
            answer = base.core(
                "internal/lens/ocr/claim",
                {
                    "worker": WORKER,
                    "contract": CONTRACT,
                    "tasks": list(TASKS),
                    "stats": stats.snapshot(),
                },
            )
        except (base.CoreError, urllib.error.URLError, OSError) as e:
            log("claim_failed", error=str(e)[:300])
            time.sleep(15)
            continue
        config.update(answer.get("config") or {})
        if answer.get("outdated"):
            log("worker_outdated", contract=CONTRACT)
        jobs = [
            j
            for j in answer.get("jobs") or []
            if j.get("task") in TASKS and int(j.get("contract", 0)) <= CONTRACT
        ]
        if not jobs:
            child.stop_if_idle(int(config.get("idle_unload", 300)))
            if once:
                return
            time.sleep(30 if answer.get("paused") or answer.get("waiting") else 10)
            continue
        for job in jobs:
            if stop["now"]:
                break  # the rest of the batch is leased again later
            started = time.monotonic()
            item: dict = {"asset": job["asset"]}
            image = job.get("image")
            if not base.KEY_RE.fullmatch(job.get("key", "")):
                item.update(error="invalid object key", permanent=True)
            elif image is not None and not PAGE_IMAGE.fullmatch(str(image)):
                item.update(error="invalid page image", permanent=True)
            else:
                path = (
                    os.path.join(base.STORAGE, "derived", image)
                    if image
                    else os.path.join(base.derived_dir(job["key"]), "preview.webp")
                )
                try:
                    item["lines"] = child.read(path, config)
                except (FileNotFoundError, ReaderStopped, StorageError, TimeoutError) as e:
                    item.update(error=str(e)[:300], permanent=False)
                except (RuntimeError, OSError, ValueError) as e:
                    item.update(error=str(e)[:300], permanent=True)
            elapsed = (time.monotonic() - started) * 1000
            stats.assets += 1
            stats.busy_ms += elapsed
            stats.last_ms = elapsed
            if item.get("error"):
                stats.failed += 1
                log("ocr_failed", asset=job["asset"], error=item["error"])
            elif item.get("lines"):
                stats.with_text += 1
            # Each photo is reported as soon as it is read: a later failure loses no finished work.
            try:
                reply = base.core("internal/lens/ocr/report", {"results": [item]})
                log("ocr_done", assets=1, accepted=reply.get("accepted"), ms=round(elapsed))
            except (base.CoreError, urllib.error.URLError, OSError) as e:
                log(
                    "report_failed", error=str(e)[:300]
                )  # the lease expires; the photo is read again
        if once:
            return


def main() -> int:
    if "--version-json" in sys.argv:  # deployment readiness (cloudy.sh workers-check)
        print(
            json.dumps(
                {
                    "family": "ocr",
                    "version": VERSION,
                    "contract": CONTRACT,
                    "tasks": list(TASKS),
                }
            )
        )
        return 0
    base.SECRET = base._secret()
    log("started", version=VERSION, contract=CONTRACT)
    threading.current_thread().name = "ocr"
    signal.signal(signal.SIGTERM, lambda *_: STOP.update(now=True))
    if "--once" in sys.argv:
        serve(once=True)
        return 0
    # The development stack starts no container again on its own (restart "no", the server's policy), so
    # the worker supervises itself: an unexpected error is logged and serving resumes after a pause that
    # grows with repeated errors (up to 5 minutes); SIGTERM still stops it.
    errors = 0
    while True:
        started = time.monotonic()
        try:
            serve()
            return 0
        except Exception as e:  # noqa: BLE001 - logged, then the worker carries on
            errors = 1 if time.monotonic() - started > 600 else errors + 1
            pause = min(300, 5 * 2 ** (errors - 1))
            log("worker_error", error=f"{type(e).__name__}: {e}"[:300], retry_in=pause)
            until = time.monotonic() + pause
            while not STOP["now"] and time.monotonic() < until:
                time.sleep(1)
            if STOP["now"]:
                return 0


if __name__ == "__main__":
    sys.exit(main())
