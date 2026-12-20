"""cloudy-faces: local face detection and recognition embeddings for Cloudy Lens.

Models with licences that allow public and commercial distribution (OpenCV Zoo, run by OpenCV's DNN module
on the CPU; docs/implementation/MODELS.md):
- detection: YuNet (`face_detection_yunet_2023mar`, MIT) on the upright preview scaled to 640 px on its long
  side, score threshold = the configured minimum score, NMS 0.4;
- alignment: five landmarks to the ArcFace template (similarity transform, Umeyama), 112x112, as SFace expects;
- recognition: SFace (`face_recognition_sface_2021dec`, Apache-2.0), 128 numbers, L2-normalised.

The worker reads previews from the storage disk (read-only), writes one small WebP per face to the
asset's derived directory (derived/<key>/faces/<id>.webp) and reports boxes, scores and embeddings to
Cloudy Core over the internal API. It never talks to anything else. Models are loaded on first use and
unloaded after `idle_unload` seconds without work; the process runs at low CPU priority.
"""

from __future__ import annotations

import base64
import errno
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
MODELS = os.environ.get("CLOUDY_FACES_MODELS", "/models/yunet-sface")
DET_FILE = "face_detection_yunet_2023mar.onnx"
REC_FILE = "face_recognition_sface_2021dec.onnx"
WORKER = os.environ.get("HOSTNAME", "faces")[:64]
VERSION = "2.0"
# Job contract with Core (cloudy_core/storage/workers.py): Core gives work only to a compatible worker,
# and this worker skips any job whose task or contract it does not know.
CONTRACT = 5
TASKS = ("faces", "crop", "quality")
DET_SIZE = 640
NMS = 0.4
THUMB = 256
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
    """YuNet and SFace (inside the engine process, see Engine). OpenCV's DNN module runs both; the thread
    count is OpenCV's, and both nets are released when the engine unloads."""

    def __init__(self) -> None:
        self.det = self.rec = None
        self.threads = 0
        self.last_used = 0.0

    def load(self, threads: int) -> None:
        if self.det is not None and threads == self.threads:
            return
        self.unload()
        cv2.utils.logging.setLogLevel(cv2.utils.logging.LOG_LEVEL_ERROR)  # JSON log lines only
        cv2.setNumThreads(threads)
        started = time.monotonic()
        self.det = cv2.FaceDetectorYN.create(
            os.path.join(MODELS, DET_FILE), "", (DET_SIZE, DET_SIZE), 0.5, NMS, 5000
        )
        self.rec = cv2.FaceRecognizerSF.create(os.path.join(MODELS, REC_FILE), "")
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

    def detect(
        self, img: np.ndarray, threshold: float, size: int = DET_SIZE
    ) -> tuple[np.ndarray, np.ndarray]:
        """Boxes (n, 5: x1 y1 x2 y2 score) and landmarks (n, 5, 2) in image pixels."""
        h, w = img.shape[:2]
        scale = size / max(h, w)
        nw, nh = max(1, round(w * scale)), max(1, round(h * scale))
        self.det.setInputSize((nw, nh))
        self.det.setScoreThreshold(threshold)
        _, found = self.det.detect(
            cv2.resize(img, (nw, nh), interpolation=cv2.INTER_AREA if scale < 1 else cv2.INTER_LINEAR)
        )
        if found is None or not len(found):
            return np.zeros((0, 5), np.float32), np.zeros((0, 5, 2), np.float32)
        found = found.astype(np.float32) / np.float32(scale)
        found[:, 14] *= np.float32(scale)  # the score is not a coordinate
        x, y, bw, bh = found[:, 0], found[:, 1], found[:, 2], found[:, 3]
        boxes = np.stack([x, y, x + bw, y + bh, found[:, 14]], axis=1)
        # YuNet's landmarks: eyes, nose tip, mouth corners, in the ArcFace template's order.
        kpss = found[:, 4:14].reshape(-1, 5, 2)
        order = boxes[:, 4].argsort()[::-1]
        return boxes[order], kpss[order]

    def embed(self, crops: list[np.ndarray]) -> np.ndarray:
        """SFace features of aligned 112x112 crops, one at a time (memory stays flat in crowd photos)."""
        out = np.vstack([self.rec.feature(c).reshape(1, -1) for c in crops]).astype(np.float32)
        return out / np.maximum(np.linalg.norm(out, axis=1, keepdims=True), 1e-12)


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


def _ramp(value: float, low: float, high: float) -> float:
    return float(min(1.0, max(0.0, (value - low) / (high - low))))


def rate(models: Models, thumb: np.ndarray, score: float, face_px: float) -> float:
    """How good a face is as a person's picture, 0-1, from its THUMB px thumbnail (the image people see, and
    the only one read when rating faces found by older workers): sharpness and exposure of the aligned face,
    a frontal pose from the landmarks, resolution on the preview, detection confidence (masks, hands and
    hair lower it) and framing. A weighted geometric mean: one bad trait is enough to rank a face low."""
    found, kpss = models.detect(thumb, 0.5, THUMB)
    centre = np.array([THUMB / 2, THUMB / 2], np.float32)
    if len(found):
        # The face the thumbnail was made for: near the centre (thumbnails shift only at photo edges), large.
        centres = (found[:, :2] + found[:, 2:4]) / 2
        sizes = np.maximum(found[:, 2] - found[:, 0], 1.0)
        i = int(np.argmin(np.linalg.norm(centres - centre, axis=1) / sizes - 0.002 * sizes))
        kps, seen = kpss[i], float(found[i][4])
        face = cv2.cvtColor(align(thumb, kps), cv2.COLOR_BGR2GRAY)
        le, re_, nose, ml, mr = kps
        eye_d = max(float(np.linalg.norm(re_ - le)), 1.0)
        roll = abs(float(np.degrees(np.arctan2(re_[1] - le[1], re_[0] - le[0]))))
        c, s_ = np.cos(np.radians(-roll)), np.sin(np.radians(-roll))
        rot = np.array([[c, -s_], [s_, c]], np.float32)
        eyes, mouth = rot @ ((le + re_) / 2), rot @ ((ml + mr) / 2)
        n = rot @ nose
        yaw = abs(float(n[0] - eyes[0])) / eye_d
        pitch = float(n[1] - eyes[1]) / max(float(mouth[1] - eyes[1]), 1.0)
        frontal = (1 - _ramp(yaw, 0.08, 0.45)) * (1 - 0.5 * _ramp(roll, 12, 40)) * (1 - _ramp(abs(pitch - 0.55), 0.12, 0.4))
        offset = float(np.linalg.norm(centres[i] - centre)) / (THUMB / 2)
    else:  # the detector does not find it again: a profile, a covered or a blurred face
        seen, frontal, offset = 0.0, 0.15, 0.5
        m = THUMB // 5
        face = cv2.resize(cv2.cvtColor(thumb[m:-m, m:-m], cv2.COLOR_BGR2GRAY), (112, 112), interpolation=cv2.INTER_AREA)
    inner = face[16:104, 16:96]
    sharp = _ramp(float(np.log10(cv2.Laplacian(inner, cv2.CV_64F).var() + 1.0)), 1.0, 2.6)
    mean, std = float(inner.mean()), float(inner.std())
    clipped = float(((inner < 8) | (inner > 247)).mean())
    exposure = (1 - _ramp(abs(mean - 120), 35, 100)) * _ramp(std, 12, 40) * (1 - _ramp(clipped, 0.05, 0.4))
    size = _ramp(face_px, 32, 160)
    confidence = (_ramp(score, 0.85, 1.0) * _ramp(seen, 0.55, 0.9)) ** 0.5
    framing = 1 - _ramp(offset, 0.15, 0.6)
    parts = ((sharp, 0.3), (frontal, 0.25), (exposure, 0.15), (size, 0.15), (confidence, 0.1), (framing, 0.05))
    return round(float(np.prod([max(v, 0.05) ** w for v, w in parts])), 4)


def quality(models: Models, job: dict, config: dict) -> dict:
    """Ratings of faces found before workers rated them (job "quality"): only their thumbnails are read,
    one at a time; never the preview or the original."""
    folder = os.path.join(derived_dir(job["key"]), "faces")
    out = []
    for f in job.get("faces") or []:
        thumb = f.get("thumb") or ""
        img = cv2.imread(os.path.join(folder, thumb + ".webp"), cv2.IMREAD_COLOR) if thumb.isalnum() else None
        value = None
        if img is not None and img.shape[:2] == (THUMB, THUMB):
            value = rate(models, img, float(f.get("score") or 0), float(f.get("px") or 0))
        out.append({"id": f["id"], "quality": value})
    return {"faces": out}


# --- jobs -------------------------------------------------------------------------------------------------


# Storage errors that pass (a USB disk resetting, a stale handle): the item is retried, within Core's attempts,
# instead of failing for good on the first read (Production 2026-12-14: five photos failed on EIO).
TRANSIENT_ERRNOS = frozenset({errno.EIO, errno.ENXIO, errno.ENODEV, errno.ESTALE, errno.EAGAIN, errno.EINTR})


def transient(e: BaseException) -> bool:
    return isinstance(e, OSError) and e.errno in TRANSIENT_ERRNOS


def derived_dir(key: str) -> str:
    if not KEY_RE.fullmatch(
        key or ""
    ):  # the storage engine's key format (a UUID); never a path
        raise ValueError("bad object key")
    # Random-tail sharding (storage review of 2026-12-12); a legacy directory is used while it exists,
    # exactly as the transfer service resolves it (transfer/internal/objects DerivedDir).
    legacy = os.path.join(STORAGE, "derived", key[0:2], key[2:4], key)
    if os.path.isdir(legacy) and not os.path.islink(legacy):
        return legacy
    return os.path.join(STORAGE, "derived", key[32:34], key[34:36], key)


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
        small = thumbnail(img, box)
        ok, data = cv2.imencode(".webp", small, [cv2.IMWRITE_WEBP_QUALITY, 82])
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
                "quality": rate(models, small, float(box[4]), float(box[2] - box[0])),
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
        item["quality"] = rate(models, thumbnail(img, np.asarray(box, dtype=np.float32)), 0.9, bw)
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
            task = {"crop": crop, "quality": quality}.get(job.get("task"), process)
            conn.send(("ok", task(models, job, config)))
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
            except (RuntimeError, OSError) as e:
                body = {"asset": job["asset"], "error": str(e)[:300], "permanent": not transient(e)}
            elapsed = (time.monotonic() - started) * 1000
            if job.get("task") in ("crop", "quality"):  # drawn faces and ratings: nothing to prune
                task = job["task"]
                if not body.get("error"):
                    try:
                        core("internal/lens/faces/" + task, body)
                        log(task + "_done", asset=job["asset"], faces=len(body["faces"]), ms=round(elapsed))
                    except (CoreError, urllib.error.URLError, OSError) as e:
                        log("report_failed", asset=job["asset"], error=str(e)[:300])
                else:
                    log(task + "_failed", asset=job["asset"], error=body["error"])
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
