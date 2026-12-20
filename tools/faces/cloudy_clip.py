"""cloudy-clip: local smart-search embeddings for Cloudy Lens.

Model: SigLIP 2 ViT-B/16 at 224 px (Google, Apache-2.0 weights), the ONNX export Immich publishes as
ViT-B-16-SigLIP2__webli, through ONNX Runtime on the CPU. Preprocessing follows the model's own
configuration (open_clip): images are resized to 224x224 with bicubic interpolation ("squash"), scaled to
[-1, 1]; text is whitespace-normalised, lower-cased without punctuation ("canonicalize"), tokenised with the
model's Gemma tokenizer and padded to 64 tokens. Both encoders output L2-normalised 768-number vectors.

Two duties, each in its own child process so that its memory goes back to the system when it is idle:
- indexing (low CPU priority): claims assets from Cloudy Core, embeds each upright preview (read-only from
  the storage disk) and reports the vectors, each with a 32x32 grey signature of the same preview that
  duplicate review uses to tell re-encoded copies from different shots (contract 2);
- queries: Core asks for the embedding of a search text over the backend network (POST /worker/clip/text,
  signed with the service secret). The text encoder's token table is memory-mapped (clip_split.py), so the
  encoder needs about 0.7 GB instead of 1.5 GB, and stays loaded `idle_unload` seconds after a query.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import resource
import signal
import string
import sys
import threading
import time
import urllib.error
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import cloudy_faces as base  # noqa: E402  (shared Core client, logging and process helpers)

MODELS = os.environ.get("CLOUDY_CLIP_MODELS", "/models/ViT-B-16-SigLIP2__webli")
WORKER = os.environ.get("HOSTNAME", "clip")[:64]
LISTEN = int(os.environ.get("CLOUDY_CLIP_PORT", "3003"))
VERSION = "1.1"
# Job contract with Core (cloudy_core/storage/workers.py). 2: reports carry the pixel signature.
CONTRACT = 3
SIGNATURE_SIDE = 32
TASKS = ("clip",)
DIM = 768
PUNCTUATION = str.maketrans("", "", string.punctuation)
SKEW = 60  # seconds a signed request stays valid


def log(event: str, **fields) -> None:
    base.log(event, **fields)


# --- models (inside child processes) ----------------------------------------------------------------------


def _session(path: str, threads: int):
    import onnxruntime as ort

    ort.disable_telemetry_events()
    ort.set_default_logger_severity(3)
    opts = ort.SessionOptions()
    opts.intra_op_num_threads = threads
    opts.inter_op_num_threads = 1
    opts.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
    opts.enable_cpu_mem_arena = False  # memory goes back after each run instead of staying in an arena
    opts.enable_mem_pattern = False
    return ort.InferenceSession(path, opts, providers=["CPUExecutionProvider"])


class Visual:
    def __init__(self, threads: int) -> None:
        cfg = json.load(open(os.path.join(MODELS, "visual", "preprocess_cfg.json"), encoding="utf-8"))
        size = cfg["size"]
        self.size = size[0] if isinstance(size, list) else int(size)
        if cfg.get("resize_mode", "squash") != "squash" or cfg.get("interpolation") != "bicubic":
            raise RuntimeError("unsupported preprocessing in preprocess_cfg.json")
        import numpy as np

        self.mean = np.array(cfg["mean"], dtype=np.float32)
        self.std = np.array(cfg["std"], dtype=np.float32)
        self.session = _session(os.path.join(MODELS, "visual", "model.onnx"), threads)
        self.input = self.session.get_inputs()[0].name

    def embed(self, path: str) -> bytes:
        import numpy as np
        from PIL import Image

        with Image.open(path) as img:
            img.draft("RGB", (self.size * 2, self.size * 2))  # JPEG: decode at a reduced size
            rgb = img.convert("RGB").resize((self.size, self.size), Image.Resampling.BICUBIC)
        x = (np.asarray(rgb, dtype=np.float32) / 255.0 - self.mean) / self.std
        out = self.session.run(None, {self.input: x.transpose(2, 0, 1)[None].astype(np.float32)})[0][0]
        return _unit(out)


class Text:
    def __init__(self, threads: int) -> None:
        import numpy as np
        from tokenizers import Tokenizer

        folder = os.path.join(MODELS, "textual")
        cfg = json.load(open(os.path.join(folder, "tokenizer_config.json"), encoding="utf-8"))
        model_cfg = json.load(open(os.path.join(MODELS, "config.json"), encoding="utf-8"))["text_cfg"]
        self.length = int(model_cfg.get("context_length", 64))
        self.canonicalize = (model_cfg.get("tokenizer_kwargs") or {}).get("clean") == "canonicalize"
        self.tokenizer = Tokenizer.from_file(os.path.join(folder, "tokenizer.json"))
        pad = cfg["pad_token"]
        self.tokenizer.enable_padding(length=self.length, pad_token=pad, pad_id=self.tokenizer.token_to_id(pad))
        self.tokenizer.enable_truncation(max_length=self.length)
        self.table = np.load(os.path.join(folder, "token_embedding.npy"), mmap_mode="r")
        self.session = _session(os.path.join(folder, "model.split.onnx"), threads)
        self.input = self.session.get_inputs()[0].name

    def clean(self, text: str) -> str:
        text = " ".join(text.split())
        return text.translate(PUNCTUATION).lower() if self.canonicalize else text

    def embed(self, text: str) -> bytes:
        import numpy as np

        ids = np.array([self.tokenizer.encode(self.clean(text)).ids], dtype=np.int64)
        out = self.session.run(None, {self.input: np.ascontiguousarray(self.table[ids])})[0][0]
        return _unit(out)


def signature(path: str) -> bytes:
    """The upright preview reduced to 32x32 grey levels (box filter): 1,024 bytes that change little with
    re-encoding, resizing or colour adjustments, and visibly with any change of content (LENS.md)."""
    from PIL import Image

    with Image.open(path) as img:
        img.draft("L", (SIGNATURE_SIDE * 8, SIGNATURE_SIDE * 8))
        grey = img.convert("L").resize((SIGNATURE_SIDE, SIGNATURE_SIDE), Image.Resampling.BOX)
        return grey.tobytes()


def _unit(v) -> bytes:
    import numpy as np

    v = np.asarray(v, dtype=np.float32)
    n = float(np.linalg.norm(v))
    if not np.isfinite(v).all() or n == 0 or v.shape != (DIM,):
        raise RuntimeError("invalid embedding")
    return (v / n).astype("<f4").tobytes()


def _child_main(conn, kind: str, threads: int, nice: int) -> None:
    try:
        os.nice(nice)
    except OSError:
        pass
    model = Visual(threads) if kind == "visual" else Text(threads)
    conn.send(("ready", None))
    while True:
        try:
            item = conn.recv()
        except EOFError:
            return
        if item is None:
            return
        try:
            conn.send(("ok", model.embed(item)))
        except FileNotFoundError as e:
            conn.send(("missing", str(e)[:300]))
        except Exception as e:  # noqa: BLE001 - one bad image must not stop the worker
            conn.send(("error", f"{type(e).__name__}: {e}"[:300]))


class Child:
    """One model in its own process: started on demand, stopped when idle (its memory returns)."""

    def __init__(self, kind: str, nice: int, timeout: float) -> None:
        self.kind, self.nice, self.timeout = kind, nice, timeout
        self.proc = self.conn = None
        self.threads = 0
        self.last_used = 0.0
        self.peak_rss = 0
        self.lock = threading.Lock()

    @property
    def loaded(self) -> bool:
        return self.proc is not None and self.proc.is_alive()

    def _start(self, threads: int) -> None:
        if self.loaded and threads == self.threads:
            return
        self._stop()
        import multiprocessing as mp

        ctx = mp.get_context("spawn")  # the HTTP thread is running: never fork a threaded process
        parent, child = ctx.Pipe()
        self.proc = ctx.Process(target=_child_main, args=(child, self.kind, threads, self.nice), daemon=True)
        started = time.monotonic()
        self.proc.start()
        child.close()
        self.conn, self.threads = parent, threads
        if not parent.poll(120) or parent.recv()[0] != "ready":
            self._kill()
            raise RuntimeError(f"{self.kind} model did not load")
        self.last_used = time.monotonic()
        log("model_loaded", model=self.kind, ms=round((time.monotonic() - started) * 1000))

    def _kill(self) -> None:
        if self.proc is not None:
            self.proc.kill()
            self.proc.join(5)
        self.proc = self.conn = None
        self.threads = 0

    def _stop(self) -> None:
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
        self.threads = 0
        log("model_unloaded", model=self.kind)

    def stop(self) -> None:
        with self.lock:
            self._stop()

    def stop_if_idle(self, idle: float) -> None:
        with self.lock:
            if self.loaded and time.monotonic() - self.last_used > idle:
                self._stop()

    def warm(self, threads: int) -> None:
        with self.lock:
            self._start(threads)

    def run(self, item, threads: int) -> bytes:
        with self.lock:
            self._start(threads)
            self.conn.send(item)
            if not self.conn.poll(self.timeout):
                self._kill()
                raise TimeoutError(f"{self.kind} encoder took too long")
            kind, value = self.conn.recv()
            self.last_used = time.monotonic()
            self.peak_rss = max(self.peak_rss, base._rss(self.proc.pid))
        if kind == "missing":
            raise FileNotFoundError(value)
        if kind == "error":
            raise RuntimeError(value)
        return value


# --- query endpoint (Core -> worker, backend network only) -------------------------------------------------


class State:
    visual = Child("visual", nice=10, timeout=120)  # indexing: below everything else on the server
    text = Child("text", nice=0, timeout=30)  # queries: someone is waiting
    config: dict = {"threads": 2, "idle_unload": 300}
    queries = 0
    query_ms = 0.0


def _verify(route: str, body: bytes, header: str) -> bool:
    parts = header.split(":")
    if len(parts) != 3 or parts[0] != "v1" or not parts[1].isdigit() or abs(time.time() - int(parts[1])) > SKEW:
        return False
    message = f"{parts[1]}\nPOST\n{route}\n{hashlib.sha256(body).hexdigest()}".encode()
    expected = hmac.new(base.SECRET, message, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, parts[2])


class Handler(BaseHTTPRequestHandler):
    server_version = "cloudy-clip"
    sys_version = ""

    def log_message(self, *_args) -> None:  # requests are logged below, without their content
        pass

    def _answer(self, status: int, body: dict) -> None:
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:
        if self.path == "/health":
            self._answer(200, {"ok": True, "text_loaded": State.text.loaded})
        else:
            self._answer(404, {"error": "not_found"})

    def do_POST(self) -> None:
        route = self.path.lstrip("/")
        if route not in ("worker/clip/text", "worker/clip/warm"):
            self._answer(404, {"error": "not_found"})
            return
        # The body is read only within bounds, before the signature is checked: a missing, malformed or
        # negative length (read(-1) would read until the connection closes) or a large one is refused.
        try:
            length = int(self.headers.get("Content-Length", ""))
        except ValueError:
            length = -1
        if not 0 <= length <= 4096:
            self._answer(413 if length > 4096 else 400, {"error": "invalid_length"})
            return
        body = self.rfile.read(length)
        if not _verify(route, body, self.headers.get("X-Cloudy-Service", "")):
            self._answer(401, {"error": "unauthorized"})
            return
        threads = int(State.config.get("threads", 2))
        try:
            if route == "worker/clip/warm":
                threading.Thread(target=State.text.warm, args=(threads,), daemon=True).start()
                self._answer(202, {"loading": not State.text.loaded})
                return
            text = str(json.loads(body).get("text") or "")[:300]
            if not text.strip():
                self._answer(400, {"error": "empty"})
                return
            started = time.monotonic()
            vector = State.text.run(text, threads)
            ms = (time.monotonic() - started) * 1000
            State.queries += 1
            State.query_ms += ms
            log("query", ms=round(ms))  # never the text itself
            self._answer(200, {"embedding": base64.b64encode(vector).decode(), "ms": round(ms)})
        except (RuntimeError, TimeoutError, ValueError) as e:
            log("query_failed", error=str(e)[:200])
            self._answer(503, {"error": "unavailable"})


# --- indexing loop ------------------------------------------------------------------------------------------


class Stats:
    def __init__(self) -> None:
        self.started = time.time()
        self.assets = self.failed = 0
        self.busy_ms = self.last_ms = 0.0

    def snapshot(self) -> dict:
        own = resource.getrusage(resource.RUSAGE_SELF)
        done = resource.getrusage(resource.RUSAGE_CHILDREN)
        rss = base._rss()
        cpu = own.ru_utime + own.ru_stime + done.ru_utime + done.ru_stime
        for child in (State.visual, State.text):
            if child.loaded:
                rss += base._rss(child.proc.pid)
                cpu += base._cpu(child.proc.pid)
        return {
            "version": VERSION,
            "worker": WORKER,
            "uptime": round(time.time() - self.started),
            "rss": rss,
            "peak_rss": own.ru_maxrss * 1024 + max(State.visual.peak_rss, State.text.peak_rss, done.ru_maxrss * 1024),
            "cpu_seconds": round(cpu, 1),
            "assets": self.assets,
            "failed": self.failed,
            "avg_ms": round(self.busy_ms / self.assets) if self.assets else None,
            "last_ms": round(self.last_ms),
            "visual_loaded": State.visual.loaded,
            "text_loaded": State.text.loaded,
            "queries": State.queries,
            "query_avg_ms": round(State.query_ms / State.queries) if State.queries else None,
            "threads": int(State.config.get("threads", 2)),
        }


def serve(once: bool = False) -> None:
    stats = Stats()
    stop = {"now": False}
    signal.signal(signal.SIGTERM, lambda *_: stop.update(now=True))
    while not stop["now"]:
        try:
            answer = base.core(
                "internal/lens/clip/claim",
                {"worker": WORKER, "contract": CONTRACT, "tasks": list(TASKS), "stats": stats.snapshot()},
            )
        except (base.CoreError, urllib.error.URLError, OSError) as e:
            log("claim_failed", error=str(e)[:300])
            time.sleep(15)
            continue
        State.config.update(answer.get("config") or {})
        idle = int(State.config.get("idle_unload", 300))
        State.text.stop_if_idle(idle)
        if answer.get("outdated"):
            log("worker_outdated", contract=CONTRACT)
        jobs = [j for j in answer.get("jobs") or [] if j.get("task") in TASKS and int(j.get("contract", 0)) <= CONTRACT]
        if not jobs:
            State.visual.stop_if_idle(idle)
            if once:
                State.visual.stop()
                return
            time.sleep(30 if answer.get("paused") else 10)
            continue
        results = []
        for job in jobs:
            started = time.monotonic()
            item = {"asset": job["asset"]}
            if not base.KEY_RE.fullmatch(job.get("key", "")):
                item.update(error="invalid object key", permanent=True)
            else:
                path = os.path.join(base.derived_dir(job["key"]), "preview.webp")
                try:
                    item["embedding"] = base64.b64encode(State.visual.run(path, int(State.config.get("threads", 2)))).decode()
                    item["signature"] = base64.b64encode(signature(path)).decode()
                except FileNotFoundError as e:
                    item.pop("embedding", None)
                    item.update(error=str(e)[:300], permanent=False)
                except (RuntimeError, TimeoutError, OSError, ValueError) as e:
                    item.pop("embedding", None)
                    item.update(error=str(e)[:300], permanent=not base.transient(e))
            elapsed = (time.monotonic() - started) * 1000
            stats.assets += 1
            stats.busy_ms += elapsed
            stats.last_ms = elapsed
            if item.get("error"):
                stats.failed += 1
                log("clip_failed", asset=job["asset"], error=item["error"])
            results.append(item)
        try:
            reply = base.core("internal/lens/clip/report", {"results": results})
            log("clip_done", assets=len(results), accepted=reply.get("accepted"), ms=round(stats.last_ms))
        except (base.CoreError, urllib.error.URLError, OSError) as e:
            log("report_failed", error=str(e)[:300])  # the leases expire; the assets run again
        if once:
            State.visual.stop()
            return
    State.visual.stop()
    State.text.stop()


def main() -> int:
    if "--version-json" in sys.argv:  # deployment readiness (cloudy.sh workers-check)
        print(json.dumps({"family": "clip", "version": VERSION, "contract": CONTRACT, "tasks": list(TASKS)}))
        return 0
    base.SECRET = base._secret()
    server = ThreadingHTTPServer(("0.0.0.0", LISTEN), Handler)  # noqa: S104 - backend network only (compose)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    log("started", version=VERSION, contract=CONTRACT, port=LISTEN)
    serve(once="--once" in sys.argv)
    server.shutdown()
    return 0


if __name__ == "__main__":
    sys.exit(main())
