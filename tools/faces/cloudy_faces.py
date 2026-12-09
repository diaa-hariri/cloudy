"""cloudy-faces: local face detection and recognition embeddings for Cloudy Lens.

Same models and processing as Immich's machine-learning service (InsightFace buffalo_l through ONNX
Runtime on the CPU):
- detection: SCRFD-10GF (`det_10g`, called RetinaFace by Immich) on a 640x640 letterbox of the upright
  preview, score threshold = the configured minimum score, NMS 0.4;
- alignment: five landmarks to the ArcFace template (similarity transform, Umeyama), 112x112;
- recognition: ArcFace ResNet-50 (`w600k_r50`), 512 numbers, L2-normalised.

The worker reads previews from the storage disk (read-only), writes one small WebP per face to the
asset's derived directory (derived/<key>/faces/<id>.webp) and reports boxes, scores and embeddings to
Cloudy Core over the internal API. It never talks to anything else. Models are loaded on first use and
unloaded after `idle_unload` seconds without work; the process runs at low CPU priority.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
import resource
import secrets
import signal
import sys
import time
import urllib.error
import urllib.request

import cv2
import numpy as np

CORE = os.environ.get("CLOUDY_CORE_URL", "http://bench:8000")
CORE_HOST = os.environ.get("CLOUDY_CORE_HOST", "cloudy.localhost")
STORAGE = os.environ.get("CLOUDY_STORAGE_ROOT", "/storage")
MODELS = os.environ.get("CLOUDY_FACES_MODELS", "/models/buffalo_l")
WORKER = os.environ.get("HOSTNAME", "faces")[:64]
VERSION = "1.2"
# Job contract with Core (cloudy_core/storage/workers.py): Core gives work only to a compatible worker,
# and this worker skips any job whose task or contract it does not know.
CONTRACT = 2
TASKS = ("faces", "crop")
DET_SIZE = 640
NMS = 0.4
THUMB = 256
REC_BATCH = 8
KEY_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
# ArcFace's reference landmarks for 112x112 crops (insightface face_align.arcface_dst).
ARCFACE_DST = np.array(
    [
        [38.2946, 51.6963],
        [73.5318, 51.5014],
        [56.0252, 71.7366],
        [41.5493, 92.3655],
        [70.7299, 92.2041],
    ],
    dtype=np.float32,
)


def log(event: str, **fields) -> None:
    print(
        json.dumps(
            {"time": time.strftime("%Y-%m-%dT%H:%M:%S"), "msg": event, **fields}
        ),
        flush=True,
    )


# --- Core client (service-signed, like cloudy-transfer and the importer) -----------------------------------


class CoreError(Exception):
    pass


def _secret() -> bytes:
    with open(
        os.environ.get("CLOUDY_SECRETS_FILE", "/run/secrets/media"), encoding="utf-8"
    ) as f:
        return base64.b64decode(json.load(f)["service_secret"])


SECRET = b""


def core(route: str, body: dict) -> dict:
    data = json.dumps(body, separators=(",", ":")).encode()
    ts = int(time.time())
    mac = hmac.new(
        SECRET,
        f"{ts}\nPOST\n{route}\n{hashlib.sha256(data).hexdigest()}".encode(),
        hashlib.sha256,
    ).hexdigest()
    req = urllib.request.Request(
        CORE + "/api/method/cloudy_core.api.v1.dispatch",
        data=data,
        method="POST",
        headers={
            "Content-Type": "application/json",
            "Host": CORE_HOST,
            "X-Cloudy-Api-Route": route,
            "X-Cloudy-Service": f"v1:{ts}:{mac}",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        raise CoreError(
            f"{route}: {e.code} {e.read()[:300].decode(errors='replace')}"
        ) from None


# --- models -----------------------------------------------------------------------------------------------


class Models:
    """ONNX Runtime sessions (inside the engine process, see Engine)."""

    def __init__(self) -> None:
        self.det = self.rec = None
        self.threads = 0
        self.last_used = 0.0
        self.anchors: dict = {}

    def load(self, threads: int) -> None:
        import onnxruntime as ort

        if self.det is not None and threads == self.threads:
            return
        self.unload()
        ort.disable_telemetry_events()  # never report anything (the container has no egress anyway)
        ort.set_default_logger_severity(3)
        opts = ort.SessionOptions()
        opts.intra_op_num_threads = threads
        opts.inter_op_num_threads = 1
        opts.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
        opts.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
        # No arena and no memory patterns: inputs vary in size (faces per photo), and an arena keeps every
        # peak; without it memory returns to the steady state after each image.
        opts.enable_cpu_mem_arena = False
        opts.enable_mem_pattern = False
        providers = ["CPUExecutionProvider"]
        started = time.monotonic()
        self.det = ort.InferenceSession(
            os.path.join(MODELS, "detection", "model.onnx"), opts, providers=providers
        )
        self.rec = ort.InferenceSession(
            os.path.join(MODELS, "recognition", "model.onnx"), opts, providers=providers
        )
        self.threads = threads
        log(
            "models_loaded",
            threads=threads,
            ms=round((time.monotonic() - started) * 1000),
        )

    def unload(self) -> None:
        if self.det is not None:
            self.det = self.rec = None
            self.threads = 0
            log("models_unloaded")

    # Detection (SCRFD) ---------------------------------------------------------------------------------

    def _centers(self, h: int, w: int, stride: int) -> np.ndarray:
        key = (h, w, stride)
        if key not in self.anchors:
            grid = np.stack(np.mgrid[:h, :w][::-1], axis=-1).astype(np.float32)
            centers = (grid * stride).reshape(-1, 2)
            self.anchors[key] = np.repeat(
                centers, 2, axis=0
            )  # two anchors per location
        return self.anchors[key]

    def detect(
        self, img: np.ndarray, threshold: float
    ) -> tuple[np.ndarray, np.ndarray]:
        """Boxes (n, 5: x1 y1 x2 y2 score) and landmarks (n, 5, 2) in image pixels."""
        h, w = img.shape[:2]
        scale = min(DET_SIZE / h, DET_SIZE / w)
        nh, nw = round(h * scale), round(w * scale)
        canvas = np.zeros((DET_SIZE, DET_SIZE, 3), dtype=np.uint8)
        canvas[:nh, :nw] = cv2.resize(img, (nw, nh), interpolation=cv2.INTER_LINEAR)
        blob = cv2.dnn.blobFromImage(
            canvas, 1.0 / 128, (DET_SIZE, DET_SIZE), (127.5, 127.5, 127.5), swapRB=True
        )
        outs = self.det.run(None, {self.det.get_inputs()[0].name: blob})
        outs = [
            o[0] if o.ndim == 3 else o for o in outs
        ]  # with or without a batch dimension
        boxes, kpss = [], []
        for i, stride in enumerate((8, 16, 32)):
            scores = outs[i].reshape(-1)
            keep = np.flatnonzero(scores >= threshold)
            if not len(keep):
                continue
            centers = self._centers(DET_SIZE // stride, DET_SIZE // stride, stride)[
                keep
            ]
            d = outs[i + 3][keep] * stride
            k = outs[i + 6][keep].reshape(-1, 5, 2) * stride
            b = np.stack(
                [
                    centers[:, 0] - d[:, 0],
                    centers[:, 1] - d[:, 1],
                    centers[:, 0] + d[:, 2],
                    centers[:, 1] + d[:, 3],
                ],
                axis=1,
            )
            boxes.append(np.hstack([b, scores[keep, None]]))
            kpss.append(centers[:, None, :] + k)
        if not boxes:
            return np.zeros((0, 5), np.float32), np.zeros((0, 5, 2), np.float32)
        boxes = np.vstack(boxes)
        kpss = np.vstack(kpss)
        boxes[:, :4] /= scale
        kpss /= scale
        order = _nms(boxes, NMS)
        return boxes[order], kpss[order]

    # Recognition (ArcFace) -----------------------------------------------------------------------------

    def embed(self, crops: list[np.ndarray]) -> np.ndarray:
        name = self.rec.get_inputs()[0].name
        parts = []
        for start in range(
            0, len(crops), REC_BATCH
        ):  # bounded batches keep memory flat in crowd photos
            blob = cv2.dnn.blobFromImages(
                crops[start : start + REC_BATCH],
                1.0 / 127.5,
                (112, 112),
                (127.5, 127.5, 127.5),
                swapRB=True,
            )
            parts.append(self.rec.run(None, {name: blob})[0])
        out = np.vstack(parts).astype(np.float32)
        return out / np.maximum(np.linalg.norm(out, axis=1, keepdims=True), 1e-12)


def _nms(dets: np.ndarray, thresh: float) -> list[int]:
    x1, y1, x2, y2, scores = dets.T
    areas = (x2 - x1 + 1) * (y2 - y1 + 1)
    order = scores.argsort()[::-1]
    keep = []
    while order.size:
        i = order[0]
        keep.append(int(i))
        xx1 = np.maximum(x1[i], x1[order[1:]])
        yy1 = np.maximum(y1[i], y1[order[1:]])
        xx2 = np.minimum(x2[i], x2[order[1:]])
        yy2 = np.minimum(y2[i], y2[order[1:]])
        inter = np.maximum(0.0, xx2 - xx1 + 1) * np.maximum(0.0, yy2 - yy1 + 1)
        ovr = inter / (areas[i] + areas[order[1:]] - inter)
        order = order[np.flatnonzero(ovr <= thresh) + 1]
    return keep


def similarity_transform(src: np.ndarray, dst: np.ndarray) -> np.ndarray:
    """Least-squares similarity transform src -> dst (Umeyama 1991, as skimage's SimilarityTransform)."""
    n = src.shape[0]
    mu_s, mu_d = src.mean(0), dst.mean(0)
    sc, dc = src - mu_s, dst - mu_d
    cov = dc.T @ sc / n
    u, s, vt = np.linalg.svd(cov)
    d = np.ones(2)
    if np.linalg.det(cov) < 0:
        d[1] = -1
    r = u @ np.diag(d) @ vt
    var = (sc**2).sum() / n
    scale = (s * d).sum() / var if var > 0 else 1.0
    t = mu_d - scale * r @ mu_s
    return np.hstack([scale * r, t[:, None]]).astype(np.float32)


def align(img: np.ndarray, kps: np.ndarray) -> np.ndarray:
    m = similarity_transform(kps.astype(np.float32), ARCFACE_DST)
    return cv2.warpAffine(img, m, (112, 112), borderValue=0.0)


def thumbnail(img: np.ndarray, box: np.ndarray) -> np.ndarray:
    """A square crop around the face with some context, THUMB px."""
    h, w = img.shape[:2]
    x1, y1, x2, y2 = box[:4]
    cx, cy = (x1 + x2) / 2, (y1 + y2) / 2
    side = max(x2 - x1, y2 - y1) * 1.6
    side = min(side, w, h)
    left = round(min(max(cx - side / 2, 0), w - side))
    top = round(min(max(cy - side / 2, 0), h - side))
    crop = img[top : top + int(side), left : left + int(side)]
    return cv2.resize(crop, (THUMB, THUMB), interpolation=cv2.INTER_AREA)


# --- jobs -------------------------------------------------------------------------------------------------


def derived_dir(key: str) -> str:
    if not KEY_RE.fullmatch(
        key or ""
    ):  # the storage engine's key format (a UUID); never a path
        raise ValueError("bad object key")
    return os.path.join(STORAGE, "derived", key[0:2], key[2:4], key)


def process(models: Models, job: dict, config: dict) -> dict:
    """Faces of one asset: boxes (0..1 of the preview), scores, embeddings and written thumbnails."""
    folder = derived_dir(job["key"])
    img = cv2.imread(os.path.join(folder, "preview.webp"), cv2.IMREAD_COLOR)
    if img is None:
        raise FileNotFoundError("preview missing or unreadable")
    h, w = img.shape[:2]
    boxes, kpss = models.detect(img, float(config.get("min_score", 0.7)))
    if not len(boxes):
        return {"faces": []}
    embeddings = models.embed([align(img, k) for k in kpss])
    faces_dir = os.path.join(folder, "faces")
    os.makedirs(faces_dir, exist_ok=True)
    out = []
    for box, emb in zip(boxes, embeddings, strict=True):
        thumb_id = secrets.token_hex(8)
        path = os.path.join(faces_dir, thumb_id + ".webp")
        ok, data = cv2.imencode(
            ".webp", thumbnail(img, box), [cv2.IMWRITE_WEBP_QUALITY, 82]
        )
        if ok:
            with open(path + ".tmp", "wb") as f:
                f.write(data.tobytes())
            os.replace(path + ".tmp", path)
        out.append(
            {
                "box": [
                    round(float(max(0, box[0]) / w), 6),
                    round(float(max(0, box[1]) / h), 6),
                    round(float(min(w, box[2]) / w), 6),
                    round(float(min(h, box[3]) / h), 6),
                ],
                "score": round(float(box[4]), 4),
                "embedding": base64.b64encode(emb.astype("<f4").tobytes()).decode(),
                "thumb": thumb_id if ok else "",
            }
        )
    return {"faces": out}


def _write_thumb(folder: str, img: np.ndarray, box) -> str:
    faces_dir = os.path.join(folder, "faces")
    os.makedirs(faces_dir, exist_ok=True)
    thumb_id = secrets.token_hex(8)
    path = os.path.join(faces_dir, thumb_id + ".webp")
    ok, data = cv2.imencode(".webp", thumbnail(img, np.asarray(box, dtype=np.float32)), [cv2.IMWRITE_WEBP_QUALITY, 82])
    if not ok:
        return ""
    with open(path + ".tmp", "wb") as f:
        f.write(data.tobytes())
    os.replace(path + ".tmp", path)
    return thumb_id


def _iou_px(a, b) -> float:
    w = max(0.0, min(a[2], b[2]) - max(a[0], b[0]))
    h = max(0.0, min(a[3], b[3]) - max(a[1], b[1]))
    union = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - w * h
    return w * h / union if union > 0 else 0.0


def crop(models: Models, job: dict, config: dict) -> dict:
    """Faces drawn by the user (job "crop"): a thumbnail of each box, and an embedding when the detector
    finds a face in and around the box (looked for in a region twice its size, at a lower threshold)."""
    folder = derived_dir(job["key"])
    img = cv2.imread(os.path.join(folder, "preview.webp"), cv2.IMREAD_COLOR)
    if img is None:
        raise FileNotFoundError("preview missing or unreadable")
    h, w = img.shape[:2]
    out = []
    for face in job.get("faces") or []:
        x1, y1, x2, y2 = (float(v) for v in face["box"])
        box = [x1 * w, y1 * h, x2 * w, y2 * h]
        item = {"id": face["id"], "thumb": _write_thumb(folder, img, box)}
        bw, bh = box[2] - box[0], box[3] - box[1]
        left, top = int(max(0, box[0] - bw / 2)), int(max(0, box[1] - bh / 2))
        right, bottom = int(min(w, box[2] + bw / 2)), int(min(h, box[3] + bh / 2))
        region = img[top:bottom, left:right]
        if region.size:
            found, kpss = models.detect(region, 0.5)
            best, best_iou = None, 0.3
            for i, d in enumerate(found):
                iou = _iou_px([d[0] + left, d[1] + top, d[2] + left, d[3] + top], box)
                if iou > best_iou:
                    best, best_iou = i, iou
            if best is not None:
                kps = kpss[best] + np.array([left, top], dtype=np.float32)
                emb = models.embed([align(img, kps)])[0]
                item["embedding"] = base64.b64encode(emb.astype("<f4").tobytes()).decode()
        out.append(item)
    return {"faces": out}


def prune_thumbs(key: str, keep: set[str]) -> None:
    """Thumbnails of earlier scans are removed once Core has the new result."""
    folder = os.path.join(derived_dir(key), "faces")
    try:
        names = os.listdir(folder)
    except FileNotFoundError:
        return
    for name in names:
        if name.endswith(".webp") and name[:-5] not in keep:
            try:
                os.remove(os.path.join(folder, name))
            except OSError:
                pass


# --- loop -------------------------------------------------------------------------------------------------


class Engine:
    """The models live in a child process: when the worker has been idle for `idle_unload` seconds the
    child exits, and its memory (models, ONNX Runtime arenas, decoded images) goes back to the system,
    which unloading inside one long-lived Python process does not achieve."""

    TIMEOUT = 180  # seconds for one asset; a stuck decode or inference is stopped

    def __init__(self) -> None:
        self.proc = None
        self.conn = None
        self.threads = 0
        self.last_used = 0.0
        self.peak_child_rss = 0

    @property
    def loaded(self) -> bool:
        return self.proc is not None and self.proc.is_alive()

    def start(self, threads: int) -> None:
        if self.loaded and threads == self.threads:
            return
        self.stop()
        import multiprocessing as mp

        ctx = mp.get_context("fork")
        parent, child = ctx.Pipe()
        self.proc = ctx.Process(target=_engine_main, args=(child, threads), daemon=True)
        self.proc.start()
        child.close()
        self.conn, self.threads = parent, threads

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
        self.threads = 0
        log("models_unloaded")

    def run(self, job: dict, config: dict) -> dict:
        self.conn.send((job, config))
        if not self.conn.poll(self.TIMEOUT):
            self.proc.kill()
            self.proc.join(5)
            self.proc = self.conn = None
            raise TimeoutError("face detection took too long")
        kind, value = self.conn.recv()
        self.last_used = time.monotonic()
        self.peak_child_rss = max(self.peak_child_rss, _rss(self.proc.pid))
        if kind == "missing":
            raise FileNotFoundError(value)
        if kind == "error":
            raise RuntimeError(value)
        return value


def _engine_main(conn, threads: int) -> None:
    models = Models()
    models.load(threads)
    while True:
        try:
            item = conn.recv()
        except EOFError:
            return
        if item is None:
            return
        job, config = item
        try:
            conn.send(("ok", (crop if job.get("task") == "crop" else process)(models, job, config)))
        except FileNotFoundError as e:
            conn.send(("missing", str(e)[:300]))
        except Exception as e:  # noqa: BLE001 - one bad image must not stop the worker
            conn.send(("error", f"{type(e).__name__}: {e}"[:300]))


def _rss(pid: int | str = "self") -> int:
    try:
        with open(f"/proc/{pid}/status") as f:
            for line in f:
                if line.startswith("VmRSS:"):
                    return int(line.split()[1]) * 1024
    except OSError:
        pass
    return 0


def _cpu(pid: int) -> float:
    try:
        with open(f"/proc/{pid}/stat") as f:
            fields = f.read().rsplit(")", 1)[1].split()
        return (int(fields[11]) + int(fields[12])) / os.sysconf("SC_CLK_TCK")
    except (OSError, IndexError, ValueError):
        return 0.0


class Stats:
    def __init__(self) -> None:
        self.started = time.time()
        self.assets = 0
        self.faces = 0
        self.failed = 0
        self.busy_ms = 0.0
        self.last_ms = 0.0

    def snapshot(self, engine: Engine) -> dict:
        own = resource.getrusage(resource.RUSAGE_SELF)
        children = resource.getrusage(
            resource.RUSAGE_CHILDREN
        )  # engines that have exited
        child_rss = _rss(engine.proc.pid) if engine.loaded else 0
        cpu = own.ru_utime + own.ru_stime + children.ru_utime + children.ru_stime
        if engine.loaded:
            cpu += _cpu(engine.proc.pid)
        return {
            "version": VERSION,
            "worker": WORKER,
            "uptime": round(time.time() - self.started),
            "rss": _rss() + child_rss,
            "peak_rss": own.ru_maxrss * 1024
            + max(engine.peak_child_rss, children.ru_maxrss * 1024),
            "cpu_seconds": round(cpu, 1),
            "assets": self.assets,
            "faces": self.faces,
            "failed": self.failed,
            "avg_ms": round(self.busy_ms / self.assets) if self.assets else None,
            "last_ms": round(self.last_ms),
            "models_loaded": engine.loaded,
            "threads": engine.threads,
        }


def serve(once: bool = False) -> None:
    engine, stats = Engine(), Stats()
    stop = {"now": False}
    signal.signal(signal.SIGTERM, lambda *_: stop.update(now=True))
    idle_unload = 300
    while not stop["now"]:
        try:
            answer = core(
                "internal/lens/faces/claim",
                {"worker": WORKER, "contract": CONTRACT, "tasks": list(TASKS), "stats": stats.snapshot(engine)},
            )
        except (CoreError, urllib.error.URLError, OSError) as e:
            log("claim_failed", error=str(e)[:300])
            time.sleep(15)
            continue
        config = answer.get("config") or {}
        idle_unload = int(config.get("idle_unload", idle_unload))
        if answer.get("outdated"):
            log("worker_outdated", contract=CONTRACT)  # Core needs a newer image: rebuild (cloudy.sh faces-build)
        jobs = [
            j for j in answer.get("jobs") or [] if j.get("task", "faces") in TASKS and int(j.get("contract", 1)) <= CONTRACT
        ]
        if not jobs:
            if engine.loaded and time.monotonic() - engine.last_used > idle_unload:
                engine.stop()
            if once:
                engine.stop()
                return
            time.sleep(30 if answer.get("paused") else 10)
            continue
        engine.start(int(config.get("threads", 2)))
        for job in jobs:
            started = time.monotonic()
            try:
                body = {"asset": job["asset"], **engine.run(job, config)}
            except FileNotFoundError as e:
                body = {
                    "asset": job["asset"],
                    "error": str(e)[:300],
                    "permanent": False,
                }
            except TimeoutError as e:
                body = {"asset": job["asset"], "error": str(e), "permanent": False}
            except RuntimeError as e:
                body = {"asset": job["asset"], "error": str(e)[:300], "permanent": True}
            elapsed = (time.monotonic() - started) * 1000
            if job.get("task") == "crop":  # drawn faces: thumbnails only, nothing to prune
                if not body.get("error"):
                    try:
                        core("internal/lens/faces/crop", body)
                        log("crop_done", asset=job["asset"], faces=len(body["faces"]), ms=round(elapsed))
                    except (CoreError, urllib.error.URLError, OSError) as e:
                        log("report_failed", asset=job["asset"], error=str(e)[:300])
                else:
                    log("crop_failed", asset=job["asset"], error=body["error"])
                continue
            try:
                reply = core("internal/lens/faces/report", body)
            except (CoreError, urllib.error.URLError, OSError) as e:
                log(
                    "report_failed", asset=job["asset"], error=str(e)[:300]
                )  # the lease expires; it runs again
                continue
            stats.assets += 1
            stats.busy_ms += elapsed
            stats.last_ms = elapsed
            if body.get("error"):
                stats.failed += 1
                log("faces_failed", asset=job["asset"], error=body["error"])
                continue
            stats.faces += len(body["faces"])
            if reply.get("accepted"):
                # Core lists the thumbnails of faces drawn by the user: they stay.
                keep = {f["thumb"] for f in body["faces"] if f["thumb"]} | set(reply.get("keep") or [])
                prune_thumbs(job["key"], keep)
            log(
                "faces_done",
                asset=job["asset"],
                faces=len(body["faces"]),
                ms=round(elapsed),
            )
        if once:
            engine.stop()
            return
    engine.stop()


def main() -> int:
    global SECRET
    if "--version-json" in sys.argv:  # deployment readiness (cloudy.sh workers-check)
        print(json.dumps({"family": "faces", "version": VERSION, "contract": CONTRACT, "tasks": list(TASKS)}))
        return 0
    try:
        os.nice(10)  # background work: everything else on the server goes first
    except OSError:
        pass
    SECRET = _secret()
    serve(once="--once" in sys.argv)
    return 0


if __name__ == "__main__":
    sys.exit(main())
