"""Cloudy scanner worker (D-178, D-183): the document feeder of eSCL network scanners into Drive.

Adapted from the Cloudy Scan Bridge (validated on a real multifunction printer): the same eSCL client, feeder
state machine, journal and retries, with the configuration read from Cloudy Core instead of a file.

- Every few seconds the worker syncs with Core (service-signed): it reports each scanner's status and the results
  of administrator tasks (discovery, probe, test scan) and receives the configuration.
- A scan starts only when paper is loaded into a feeder that was seen empty, the scanner is idle and the paper has
  rested a few seconds. Copying, faxing, printing and the glass are never touched, a busy scanner is left alone,
  and paper already in the feeder at start-up is never scanned.
- The device's eSCL UUID is checked before every scan, so a changed address never scans on another device.
- Pages are kept in the spool (journal in SQLite) until the PDF is verified in Drive. OCR runs in the separate
  OCR service (no network), which shares only the spool.
- Uploads use the scanner's own credential, which can only upload into its destination.
- Logs carry states, counts and errors, never document text or credentials.
- Separator sheets (D-200, per scanner, off by default): a finished feed is first read by the OCR service's
  detector; positively identified separator pages divide it into documents, each a scan of its own (OCR, upload,
  verification and Drive's naming as any scan). Any doubt files the whole feed as one PDF, as without the setting.
  The feed's pages stay in the spool until every document is verified.
- Manual duplex (D-202, per scanner, off by default): a feed that starts with the duplex control sheet opens a
  duplex session (journal table `duplex`). The next feed of that scanner, started within the waiting period after
  the first pass completed, is its second pass: with the same number of pages, no control sheet and not the same
  sides again, the two passes are interleaved (the scanner's calibrated order and turn) into one document, which
  then follows the ordinary path (OCR, upload, verification, Drive's naming). Anything else keeps every page and
  waits for an administrator (recovery). Separation is off inside a session; nothing changes the scanner's setting.
"""

from __future__ import annotations

import base64
import concurrent.futures
import datetime as dt
import hashlib
import hmac
import ipaddress
import json
import os
import shutil
import socket
import sqlite3
import ssl
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
import xml.etree.ElementTree as ET
from zoneinfo import ZoneInfo

VERSION = "1.3.0"
SPOOL = os.environ.get("CLOUDY_SCANNER_SPOOL", "/spool")
CORE = os.environ.get("CLOUDY_CORE_URL", "http://bench:8000")
CORE_HOST = os.environ.get("CLOUDY_CORE_HOST", "cloudy.localhost")
TRANSFER = os.environ.get("CLOUDY_TRANSFER_URL", "http://transfer:8080")
SYNC_SECONDS = 5  # while a scanner is set up; Core says how long to wait between syncs (longer when off)
POLL_SECONDS = 3
SETTLE_SECONDS = float(os.environ.get("CLOUDY_SCANNER_SETTLE_SECONDS", "6"))
KEEP_VERIFIED_DAYS = 7
KEEP_INCOMPLETE_DAYS = 14
SEPARATION_TIMEOUT = 20 * 60  # the detector's answer is awaited this long, then the feed is filed whole
DUPLEX_WAIT = 120  # seconds after the first pass completed for the second pass to start (the scanner may say)
# A second-pass page is the same side scanned again when it matches one first-pass page this closely and clearly
# better than any other (pages of one template resemble each other alike and are not judged), or, with a single
# first-pass page, at least SAME_SIDE_ALONE (measured: tests/scanner/image/test_duplex.py).
SAME_SIDE, SAME_SIDE_MARGIN, SAME_SIDE_ALONE = 0.92, 0.05, 0.92
CHUNK = 8 << 20
ESCL_NS = {
    "pwg": "http://www.pwg.org/schemas/2010/12/sm",
    "scan": "http://schemas.hp.com/imaging/escl/2011/05/03",
}
# eSCL over HTTPS uses self-signed certificates that no authority signs: the certificate seen when the
# administrator probed the device is pinned (SHA-256 of its DER form) and every connection must present it.
PIN_CONTEXT = ssl.create_default_context()
PIN_CONTEXT.check_hostname = False
PIN_CONTEXT.verify_mode = (
    ssl.CERT_NONE
)  # replaced by the pin check in PinnedHTTPS (never used without it)

STOP = threading.Event()
WAKE = threading.Event()
LOCK = threading.Lock()
CONFIG: dict = {"scanners": {}, "time_zone": "UTC"}
STATE: dict[str, dict] = {}  # per scanner: what the status report says
RESULTS: list[dict] = []


def log(msg: str) -> None:
    print(f"{dt.datetime.now().isoformat(timespec='seconds')} {msg}", flush=True)


def now() -> str:
    return dt.datetime.now(dt.UTC).isoformat(timespec="seconds")


# --- Core ---------------------------------------------------------------------------------------------------


def _secret() -> bytes:
    with open(
        os.environ.get("CLOUDY_SECRETS_FILE", "/run/secrets/media"), encoding="utf-8"
    ) as f:
        return base64.b64decode(json.load(f)["service_secret"])


SECRET = b""


class CoreError(Exception):
    def __init__(self, status: int, text: str):
        super().__init__(f"{status}: {text[:200]}")
        self.status = status


def core(
    method: str, route: str, body: dict | None = None, scanner_token: str | None = None
) -> dict:
    """A Core API call on the backend network: service-signed (internal routes) or with a scanner's credential."""
    data = json.dumps(body, separators=(",", ":")).encode() if body is not None else b""
    headers = {
        "Host": CORE_HOST,
        "X-Cloudy-Api-Route": route,
        "Accept": "application/json",
    }
    if body is not None:
        headers["Content-Type"] = "application/json"
    if scanner_token:
        headers["X-Cloudy-Scanner"] = scanner_token
    else:
        ts = int(time.time())
        mac = hmac.new(
            SECRET,
            f"{ts}\n{method}\n{route}\n{hashlib.sha256(data).hexdigest()}".encode(),
            hashlib.sha256,
        )
        headers["X-Cloudy-Service"] = f"v1:{ts}:{mac.hexdigest()}"
    req = urllib.request.Request(
        CORE + "/api/method/cloudy_core.api.v1.dispatch",
        data=data if body is not None else None,
        method=method,
        headers=headers,
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        raise CoreError(e.code, e.read()[:300].decode(errors="replace")) from None


# --- journal ------------------------------------------------------------------------------------------------

_local = threading.local()


def db() -> sqlite3.Connection:
    c = getattr(_local, "db", None)
    if c is None:
        c = sqlite3.connect(
            os.path.join(SPOOL, "journal.sqlite"), timeout=30, isolation_level=None
        )
        c.row_factory = sqlite3.Row
        c.execute("pragma journal_mode=wal")
        c.execute(
            """create table if not exists scans (
                id text primary key, scanner text not null, created_at text not null, name text not null,
                status text not null, pages integer default 0, attempts integer default 0, next_try real default 0,
                error text, ocr text, size integer, sha256 text, upload_id text, ticket text, tus_token text,
                node_id text, folder_id text, verified_at text, updated_at text)"""
        )
        # Separator sheets (D-200): whether the feed is to be separated (the setting when it was scanned), the
        # document's feed and place in it, and the feed's outcome (JSON).
        have = {r[1] for r in c.execute("pragma table_info(scans)")}
        for col, decl in (("separate", "integer default 0"), ("parent", "text"), ("part", "integer"),
                          ("parts", "integer"), ("separation", "text")):  # fmt: skip
            if col not in have:
                c.execute(f"alter table scans add column {col} {decl}")
        # Manual duplex (D-202): whether the scanner did manual duplex when the feed was scanned, when the feed
        # completed (epoch), the duplex session a feed belongs to, the assembled document's pages to turn (JSON)
        # and the scanner's settings fingerprint it must still match when it is filed.
        for col, decl in (("duplex", "integer default 0"), ("scanned_at", "real"), ("session", "text"),
                          ("rotate", "text"), ("cfg", "text")):  # fmt: skip
            if col not in have:
                c.execute(f"alter table scans add column {col} {decl}")
        c.execute(
            """create table if not exists duplex (
                id text primary key, scanner text not null, state text not null, front_pages integer not null,
                deadline real not null, back text, doc text, cfg text, order_ text not null, rotation integer not null,
                reason text, result text, created_at text not null, updated_at text not null)"""
        )
        _local.db = c
    return c


def setv(sid: str, **kw) -> None:
    kw["updated_at"] = now()
    db().execute(
        f"update scans set {', '.join(f'{k}=?' for k in kw)} where id=?",
        (*kw.values(), sid),
    )


def sdir(sid: str) -> str:
    return os.path.join(SPOOL, "scans", sid)


# --- eSCL ---------------------------------------------------------------------------------------------------


class ScannerBusy(Exception):
    pass


def private_host(address: str) -> bool:
    """The scanner's host resolves only to private, link-local or ULA addresses (never a public one)."""
    host = urllib.parse.urlsplit(address).hostname or ""
    try:
        infos = socket.getaddrinfo(host, None, proto=socket.IPPROTO_TCP)
    except OSError:
        return False
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        ip = getattr(ip, "ipv4_mapped", None) or ip  # ::ffff:a.b.c.d is checked as a.b.c.d
        if not (ip.is_private or ip.is_link_local) or ip.is_loopback or ip.is_multicast:
            return False
        if any(ip in net for net in METADATA_NETS):  # cloud instance metadata (IPv4 link-local, AWS's IPv6 endpoint)
            return False
    return bool(infos)


METADATA_NETS = (ipaddress.ip_network("169.254.0.0/16"), ipaddress.ip_network("fd00:ec2::254/128"))


class SameHostRedirects(urllib.request.HTTPRedirectHandler):
    """Follows a redirect only to the same host (a scanner moving http to https); anything else is refused."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if urllib.parse.urlsplit(newurl).hostname != urllib.parse.urlsplit(req.full_url).hostname:
            raise RuntimeError("the scanner pointed elsewhere")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


class PinMismatch(Exception):
    pass


def _pinned_handler(pin: str | None, record: dict | None):
    """An HTTPS handler that accepts the device's self-signed certificate only if its SHA-256 is `pin`; with
    `record` instead (probe), it accepts it once and records its fingerprint for the administrator to keep."""

    class PinnedConnection(urllib.request.http.client.HTTPSConnection):
        def connect(self):
            super().connect()
            der = self.sock.getpeercert(binary_form=True) or b""
            seen = hashlib.sha256(der).hexdigest()
            if record is not None:
                record["tls_sha256"] = seen
            elif not pin or not hmac.compare_digest(seen, pin):
                self.sock.close()
                raise PinMismatch("the scanner's certificate changed")

    class Handler(urllib.request.HTTPSHandler):
        def https_open(self, req):
            return self.do_open(
                lambda host, **kw: PinnedConnection(
                    host, context=PIN_CONTEXT, timeout=kw.get("timeout")
                ),
                req,
            )

    return Handler()


def escl(address: str, method: str, path: str, data: bytes | None = None, timeout: float = 15, pin: str | None = None,
         record: dict | None = None):  # fmt: skip
    url = path if path.startswith("http") else address + path
    if urllib.parse.urlsplit(url).netloc != urllib.parse.urlsplit(address).netloc:
        raise RuntimeError(
            "the scanner pointed elsewhere"
        )  # a job location on another host is refused
    req = urllib.request.Request(url, data=data, method=method)
    if data is not None:
        req.add_header("Content-Type", "text/xml")
    if url.startswith("https"):
        return urllib.request.build_opener(_pinned_handler(pin, record), SameHostRedirects).open(
            req, timeout=timeout
        )
    return urllib.request.build_opener(SameHostRedirects).open(req, timeout=timeout)


def parse_xml(raw: bytes) -> ET.Element:
    """A device's XML answer. ElementTree never fetches external entities and expat (2.4+) bounds entity
    expansion; a document type or entity declaration is refused anyway, and answers are read up to 1 MiB."""
    if b"<!DOCTYPE" in raw or b"<!ENTITY" in raw:
        raise ValueError("unexpected XML declarations")
    return ET.fromstring(raw)


def capabilities(
    address: str, timeout: float = 10, pin: str | None = None, probe: bool = False
) -> dict:
    seen: dict = {}
    with escl(
        address,
        "GET",
        "/eSCL/ScannerCapabilities",
        timeout=timeout,
        pin=pin,
        record=seen if probe else None,
    ) as r:
        root = parse_xml(r.read(1 << 20))
    adf = root.find("scan:Adf", ESCL_NS)
    resolutions = sorted(
        {
            int(x.text)
            for x in root.iterfind(
                ".//scan:DiscreteResolution/scan:XResolution", ESCL_NS
            )
            if (x.text or "").isdigit()
        }
    )
    modes = sorted(
        {m.text for m in root.iterfind(".//scan:ColorMode", ESCL_NS) if m.text}
    )
    return {
        "address": address,
        "uuid": (root.findtext("scan:UUID", "", ESCL_NS) or "").strip().lower(),
        "make_model": (root.findtext("pwg:MakeAndModel", "", ESCL_NS) or "").strip()[
            :140
        ],
        "feeder": adf is not None,
        "duplex": adf is not None
        and adf.find("scan:AdfDuplexInputCaps", ESCL_NS) is not None,
        "resolutions": resolutions[:12],
        "color_modes": modes[:6],
        "tls_sha256": seen.get("tls_sha256"),
    }


def scanner_status(address: str, pin: str | None = None) -> dict:
    with escl(address, "GET", "/eSCL/ScannerStatus", timeout=5, pin=pin) as r:
        root = parse_xml(r.read(1 << 20))
    jobs = {}
    for j in root.iterfind(".//scan:JobInfo", ESCL_NS):
        uid = j.findtext("pwg:JobUuid", "", ESCL_NS)
        jobs[uid] = {
            "state": j.findtext("pwg:JobState", "", ESCL_NS),
            "reasons": [e.text for e in j.iterfind(".//pwg:JobStateReason", ESCL_NS)],
        }
    return {
        "state": root.findtext("pwg:State", "", ESCL_NS),
        "adf": root.findtext("scan:AdfState", "", ESCL_NS),
        "jobs": jobs,
    }


def scan_settings(c: dict) -> bytes:
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<scan:ScanSettings xmlns:scan="{ESCL_NS["scan"]}" xmlns:pwg="{ESCL_NS["pwg"]}">
  <pwg:Version>2.0</pwg:Version>
  <scan:Intent>Document</scan:Intent>
  <pwg:ScanRegions><pwg:ScanRegion>
    <pwg:ContentRegionUnits>escl:ThreeHundredthsOfInches</pwg:ContentRegionUnits>
    <pwg:XOffset>0</pwg:XOffset><pwg:YOffset>0</pwg:YOffset>
    <pwg:Width>2480</pwg:Width><pwg:Height>3508</pwg:Height>
  </pwg:ScanRegion></pwg:ScanRegions>
  <pwg:InputSource>Feeder</pwg:InputSource>
  <scan:Duplex>false</scan:Duplex>
  <scan:ColorMode>{c["color_mode"]}</scan:ColorMode>
  <scan:XResolution>{int(c["resolution"])}</scan:XResolution><scan:YResolution>{int(c["resolution"])}</scan:YResolution>
  <pwg:DocumentFormat>image/jpeg</pwg:DocumentFormat>
  <scan:DocumentFormatExt>image/jpeg</scan:DocumentFormatExt>
</scan:ScanSettings>""".encode()


def check_identity(c: dict, st: dict) -> bool:
    if not private_host(c["address"]):
        st["identity"] = "refused: not a private address"
        return False
    try:
        caps = capabilities(c["address"], pin=c.get("tls_sha256"))
    except Exception as e:  # noqa: BLE001 - a scanner or network fault must never stop the worker
        st["identity"] = f"unverified ({type(e).__name__})"
        return False
    if caps["uuid"] != c["device_uuid"]:
        st["identity"] = "mismatch: another device answers at this address"
        return False
    st["identity"] = "verified"
    st["adf_duplex"] = caps["duplex"]  # native duplex as the device advertises it (D-202: reported, not used)
    return True


def local_now() -> dt.datetime:
    try:
        return dt.datetime.now(ZoneInfo(CONFIG.get("time_zone") or "UTC")).replace(
            tzinfo=None
        )
    except Exception:  # noqa: BLE001 - a scanner or network fault must never stop the worker
        return dt.datetime.now()


def scan_feeder(c: dict, st: dict, reason: str) -> dict:
    """One feeder job: pages into the spool. Never raises; returns the outcome."""
    if not check_identity(c, st):
        st["last_error"] = f"{now()} identity: {st['identity']}"
        log(f"scanner {c['id'][:8]}: scan refused ({st['identity']})")
        return {"ok": False, "error": st["identity"]}
    started = local_now()
    sid = started.strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:6]
    name = started.strftime("Scan %Y-%m-%d %H-%M-%S.pdf")
    os.makedirs(sdir(sid), mode=0o700)
    db().execute(
        "insert into scans (id, scanner, created_at, name, status, updated_at, separate, duplex) values (?,?,?,?,?,?,?,?)",
        (sid, c["id"], now(), name, "scanning", now(), 1 if c.get("separation") else 0, 1 if c.get("duplex") else 0),
    )
    st["scanning"] = sid
    log(f"scanner {c['id'][:8]}: scan {sid} starting ({reason})")
    pages, job, address, pin = 0, None, c["address"], c.get("tls_sha256")
    try:
        try:
            with escl(
                address, "POST", "/eSCL/ScanJobs", scan_settings(c), timeout=30, pin=pin
            ) as r:
                job = r.headers["Location"]
        except urllib.error.HTTPError as e:
            if e.code == 503:
                raise ScannerBusy("scanner busy") from None
            raise
        job = urllib.parse.urljoin(address + "/", urllib.parse.urlsplit(job).path)
        juid = job.rstrip("/").rsplit("/", 1)[-1]
        idle_deadline, misses = time.time() + 120, 0
        while True:
            if STOP.is_set():
                raise RuntimeError("service stopping")
            try:
                with escl(
                    address, "GET", job + "/NextDocument", timeout=120, pin=pin
                ) as r:
                    data = r.read(64 << 20)
                if not data.startswith(b"\xff\xd8"):
                    raise RuntimeError("page is not a JPEG")
                pages += 1
                tmp = os.path.join(sdir(sid), f".p{pages:04d}.jpg")
                with open(tmp, "wb") as f:
                    f.write(data)
                    f.flush()
                    os.fsync(f.fileno())
                os.replace(tmp, os.path.join(sdir(sid), f"p{pages:04d}.jpg"))
                setv(sid, pages=pages)
                idle_deadline, misses = time.time() + 120, 0
                time.sleep(
                    0.5
                )  # an immediate next request can get a premature 404 while the next sheet feeds
                continue
            except urllib.error.HTTPError as e:
                if e.code == 503:
                    if time.time() > idle_deadline:
                        raise RuntimeError(
                            "no page from the scanner for 2 minutes"
                        ) from None
                    time.sleep(1)
                    continue
                if e.code not in (404, 410):
                    raise
            # 404: the end of the feed, or a premature answer while a sheet still feeds (as sane-airscan)
            s = scanner_status(address, pin)
            js = s["jobs"].get(juid, {})
            misses += 1
            if (
                js.get("state") in ("Processing", "Pending")
                or s["adf"] == "ScannerAdfLoaded"
            ) and misses < 30:
                time.sleep(1)
                continue
            if s["adf"] == "ScannerAdfLoaded" and pages:
                raise RuntimeError(
                    f"scanner stopped with paper left in the feeder after {pages} page(s)"
                )
            state = js.get("state") or "unknown"
            if state == "Completed" and pages > 0:
                setv(sid, status="scanned", scanned_at=time.time())
                log(f"scanner {c['id'][:8]}: scan {sid} complete, {pages} page(s)")
                try:
                    escl(address, "DELETE", job, timeout=10, pin=pin).close()
                except Exception:  # noqa: BLE001, S110 - a scanner or network fault must never stop the worker
                    pass
                st["last_scan_at"] = now()
                WAKE.set()
                return {"ok": True, "pages": pages, "scan": sid}
            raise RuntimeError(f"job {state} after {pages} page(s)")
    except Exception as e:  # noqa: BLE001 - a scanner or network fault must never stop the worker
        msg = str(e)[:300]
        if job:
            try:
                escl(address, "DELETE", job, timeout=10, pin=pin).close()
            except Exception:  # noqa: BLE001, S110 - a scanner or network fault must never stop the worker
                pass
        if pages == 0:
            shutil.rmtree(sdir(sid), ignore_errors=True)
            db().execute("delete from scans where id=?", (sid,))
            log(f"scanner {c['id'][:8]}: nothing scanned: {msg}")
        else:
            setv(sid, status="incomplete", error=msg)
            log(
                f"scanner {c['id'][:8]}: scan {sid} incomplete after {pages} page(s), kept, not uploaded: {msg}"
            )
        st["last_error"] = f"{now()} scan: {msg}"
        return {"ok": False, "error": msg, "pages": pages}
    finally:
        st["scanning"] = None


def feeder_loop(scanner_id: str) -> None:
    """Poll one scanner's feeder; scan on a fresh empty -> loaded transition only."""
    st = STATE.setdefault(
        scanner_id, {"armed": False, "scanner": "unknown", "feeder": "unknown"}
    )
    st["armed"] = False  # paper already loaded at start-up is never scanned
    loaded_since, failures = None, 0
    while not STOP.is_set():
        with LOCK:
            c = CONFIG["scanners"].get(scanner_id)
        if not c:
            STATE.pop(scanner_id, None)
            return  # removed
        st["tick"] = now()
        if c["state"] == "disabled":
            st.update(scanner="disabled", feeder="unknown", armed=False)
            STOP.wait(SYNC_SECONDS)
            continue
        try:
            if not private_host(c["address"]):
                raise RuntimeError("not a private address")
            s = scanner_status(c["address"], c.get("tls_sha256"))
            failures = 0
            st["scanner"], st["feeder"] = s["state"], s["adf"]
        except Exception:  # noqa: BLE001 - a scanner or network fault must never stop the worker
            failures += 1
            st["scanner"], st["feeder"] = "unreachable", "unknown"
            loaded_since = None
            STOP.wait(min(60, POLL_SECONDS * 2 ** min(failures, 5)))
            continue
        trigger = st.pop("trigger", None)
        if trigger:
            if s["adf"] == "ScannerAdfLoaded" and s["state"] == "Idle":
                outcome = scan_feeder(c, st, "test scan")
            else:
                outcome = {
                    "ok": False,
                    "error": f"feeder {s['adf'] or 'unknown'}, scanner {s['state'] or 'unknown'}",
                }
            RESULTS.append({"task": trigger, "ok": outcome["ok"], "result": outcome})
            st["armed"], loaded_since = False, None
            continue
        if s["adf"] == "ScannerAdfEmpty":
            st["armed"], loaded_since = True, None
        elif s["adf"] == "ScannerAdfLoaded" and st["armed"]:
            if c["state"] == "paused":
                st["armed"] = False  # paper loaded while paused: left alone
            elif s["state"] != "Idle":
                st["armed"] = False  # copying or other use: left alone
            elif loaded_since is None:
                loaded_since = time.time()
            elif time.time() - loaded_since >= SETTLE_SECONDS:
                st["armed"], loaded_since = False, None
                scan_feeder(c, st, "paper loaded")
                continue
            STOP.wait(1)
            continue
        STOP.wait(POLL_SECONDS)


# --- OCR (separate service) and upload ---------------------------------------------------------------------


def ocr_request(r: sqlite3.Row, c: dict) -> None:
    """Hand the pages to the OCR service: spool/ocr/<id>/ holds the request; the answer is result.json."""
    work = os.path.join(SPOOL, "ocr", r["id"])
    result = os.path.join(work, "result.json")
    if os.path.exists(result):
        with open(result, encoding="utf-8") as f:
            res = json.load(f)
        final = os.path.join(sdir(r["id"]), "scan.pdf")
        produced = os.path.join(work, "out.pdf")
        if not res.get("ok") or not os.path.exists(produced):
            raise RuntimeError("OCR service: " + str(res.get("error", "failed"))[:200])
        if r["parent"] and res.get("pages") != r["pages"]:
            # A document of a separated feed must hold exactly its pages; never upload it otherwise.
            shutil.rmtree(work, ignore_errors=True)
            setv(r["id"], status="hold", error=f"page count: {res.get('pages')} in the PDF, {r['pages']} expected")
            log(f"scan {r['id']}: HOLD, the PDF does not have its {r['pages']} page(s) (kept in the spool)")
            return
        os.replace(produced, final)
        shutil.rmtree(work, ignore_errors=True)
        setv(r["id"], status="ready", ocr=res.get("ocr", "none"), size=os.path.getsize(final), sha256=sha256_of(final),
             error=None, next_try=0)  # fmt: skip
        log(
            f"scan {r['id']}: PDF ready ({os.path.getsize(final) // 1024} KiB, text layer {res.get('ocr')})"
        )
        return
    if not os.path.exists(os.path.join(work, "request.json")):
        os.makedirs(work, mode=0o700, exist_ok=True)
        for p in sorted(os.listdir(sdir(r["id"]))):
            if p.startswith("p") and p.endswith(".jpg"):
                shutil.copyfile(os.path.join(sdir(r["id"]), p), os.path.join(work, p))
        tmp = os.path.join(work, ".request.json")
        with open(tmp, "w", encoding="utf-8") as f:
            req = {"resolution": int(c.get("resolution", 300)), "languages": c.get("ocr_languages", "eng")}
            if r["rotate"]:
                req["rotate"] = json.loads(r["rotate"])  # pages of an assembled duplex document to turn (D-202)
            json.dump(req, f)
        os.replace(tmp, os.path.join(work, "request.json"))
    setv(r["id"], next_try=time.time() + 5)  # look again shortly


# --- separator sheets (D-200) ---------------------------------------------------------------------------------


def plan_parts(classes: list[str]) -> tuple[str, list[list[int]]]:
    """The feed's documents from the detector's page classes (0-based page indexes).

    "none": no separator, the feed is one document as before; "unclear": a page was neither certainly a separator
    nor certainly not, so the feed stays whole; "separators_only": nothing but separator sheets; "split": the
    documents, in page order. Every page is accounted for: separators plus the documents' pages are the feed."""
    if not classes or any(c not in ("separator", "document", "uncertain") for c in classes):
        return "failed", []
    if "uncertain" in classes:
        return "unclear", []
    if "separator" not in classes:
        return "none", []
    parts: list[list[int]] = []
    current: list[int] = []
    for i, c in enumerate(classes):
        if c == "separator":
            if current:
                parts.append(current)
            current = []
        else:
            current.append(i)
    if current:
        parts.append(current)
    if not parts:
        return "separators_only", []
    flat = [i for part in parts for i in part]
    separators = [i for i, c in enumerate(classes) if c == "separator"]
    if (
        flat != [i for i, c in enumerate(classes) if c == "document"]
        or len(flat) + len(separators) != len(classes)
        or any(part[-1] - part[0] + 1 != len(part) for part in parts)
    ):
        raise AssertionError("page accounting")  # cannot happen: guards the invariant
    return "split", parts


def _pages(sid: str) -> list[str]:
    return sorted(p for p in os.listdir(sdir(sid)) if p.startswith("p") and p.endswith(".jpg"))


def _outcome(sid: str, outcome: str, **kw) -> str:
    return json.dumps({"outcome": outcome, "at": now(), **kw})


def file_whole(r: sqlite3.Row, outcome: str, reason: str) -> None:
    """The feed as one document, exactly as without separation (same pages, same name)."""
    shutil.rmtree(os.path.join(SPOOL, "separate", r["id"]), ignore_errors=True)
    shown = r["separate"] or outcome == "manual"  # a duplex-only scanner shows no separation outcome
    setv(r["id"], status="scanned", separate=0, duplex=0, next_try=0,
         separation=_outcome(r["id"], outcome, pages=r["pages"]) if shown else r["separation"])  # fmt: skip
    log(f"scan {r['id']}: filed as one document ({outcome}: {reason})")


def separate_request(r: sqlite3.Row, c: dict) -> None:
    """A finished feed to the detector: its pages' fingerprints first (manifest.json), then a copy for the OCR
    service (spool/separate/<id>/)."""
    sid = r["id"]
    if r["duplex"] and _earlier_undecided(r):
        setv(sid, next_try=time.time() + 2)  # a duplex scanner's feeds are decided one after the other
        return
    pages = _pages(sid)
    manifest = os.path.join(sdir(sid), "manifest.json")
    if not os.path.exists(manifest):
        tmp = manifest + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"pages": [{"name": p, "sha256": sha256_of(os.path.join(sdir(sid), p))} for p in pages]}, f)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, manifest)
    work = os.path.join(SPOOL, "separate", sid)
    if not os.path.exists(os.path.join(work, "request.json")):
        shutil.rmtree(work, ignore_errors=True)
        os.makedirs(work, mode=0o700)
        for p in pages:
            shutil.copyfile(os.path.join(sdir(sid), p), os.path.join(work, p))
        req = {"v": 2, "resolution": int(c.get("resolution", 300))}
        if r["duplex"]:
            req.update(v=3, duplex=True, thumbs=True)
            s = _waiting_for(r)
            if s is not None:  # a possible second pass: compared with the first pass's pages
                shutil.copyfile(os.path.join(sdir(s["id"]), "fronts.json"), os.path.join(work, "fronts.json"))
                req["compare"] = "fronts.json"
        tmp = os.path.join(work, ".request.json")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(req, f)
        os.replace(tmp, os.path.join(work, "request.json"))
    setv(sid, status="separating", next_try=time.time() + 2)


def separate_result(r: sqlite3.Row) -> None:
    sid = r["id"]
    work = os.path.join(SPOOL, "separate", sid)
    result = os.path.join(work, "result.json")
    if not os.path.exists(result):
        try:
            age = time.time() - os.path.getmtime(os.path.join(work, "request.json"))
        except OSError:
            setv(sid, status="scanned", next_try=0)  # the request is gone (spool restored): ask again
            return
        if age > SEPARATION_TIMEOUT:
            return file_whole(r, "failed", "no answer from the detector")
        setv(sid, next_try=time.time() + 3)
        return
    try:
        with open(result, encoding="utf-8") as f:
            res = json.load(f)
    except ValueError:
        res = {"ok": False, "error": "unreadable answer"}
    with open(os.path.join(sdir(sid), "manifest.json"), encoding="utf-8") as f:
        manifest = json.load(f)["pages"]
    pages = _pages(sid)
    if [m["name"] for m in manifest] != pages or any(
        sha256_of(os.path.join(sdir(sid), m["name"])) != m["sha256"] for m in manifest
    ):
        setv(sid, status="hold", error="the feed's pages changed in the spool")
        log(f"scan {sid}: HOLD, its pages no longer match their fingerprints (kept in the spool)")
        return
    found = res.get("pages") if res.get("ok") else None
    if not isinstance(found, list) or [x.get("page") for x in found] != pages:
        if r["duplex"] and (_waiting_for(r) is not None):
            # A possible second pass that could not be read: never filed alone, kept with its session.
            shutil.rmtree(work, ignore_errors=True)
            return duplex_back(r, None, manifest, pages)
        return file_whole(r, "failed", str(res.get("error") or "the detector's answer does not cover the feed")[:120])
    if r["duplex"]:
        shutil.rmtree(work, ignore_errors=True)
        if _waiting_for(r) is not None:
            return duplex_back(r, found, manifest, pages)
        if any(x.get("class") == "duplex" for x in found):
            return duplex_front(r, found, manifest, pages)
        if not r["separate"]:
            return file_whole(r, "none", "no duplex sheet")
    outcome, parts = plan_parts([x.get("class") for x in found])
    separators = sum(1 for x in found if x.get("class") == "separator")
    if outcome in ("none", "unclear", "failed"):
        reasons = sorted({x.get("reason", "") for x in found if x.get("class") == "uncertain"})
        return file_whole(r, outcome, "; ".join(reasons)[:120] or outcome)
    if outcome == "separators_only":
        shutil.rmtree(work, ignore_errors=True)
        setv(sid, status="separators", separation=_outcome(sid, outcome, pages=len(pages), separators=separators))
        log(f"scan {sid}: only separator sheets ({len(pages)} page(s)); kept, nothing filed")
        return
    # The documents: their pages linked from the feed (same bytes, checked), then all rows in one transaction.
    base = r["name"][:-4] if r["name"].endswith(".pdf") else r["name"]
    rows = []
    for k, part in enumerate(parts, 1):
        cid = f"{sid}-d{k:02d}"
        cdir = sdir(cid)
        os.makedirs(cdir, mode=0o700, exist_ok=True)
        for j, i in enumerate(part, 1):
            src, dst = os.path.join(sdir(sid), pages[i]), os.path.join(cdir, f"p{j:04d}.jpg")
            if not (os.path.exists(dst) and sha256_of(dst) == manifest[i]["sha256"]):
                tmp = dst + ".tmp"
                shutil.copyfile(src, tmp)
                os.replace(tmp, dst)
            if sha256_of(dst) != manifest[i]["sha256"]:
                raise RuntimeError("a document page differs from the feed's page")
        name = r["name"] if len(parts) == 1 else f"{base} - {k} of {len(parts)}.pdf"
        rows.append((cid, r["scanner"], r["created_at"], name, "scanned", len(part), sid, k, len(parts), now()))
    con = db()
    con.execute("begin immediate")
    try:
        con.executemany(
            "insert or ignore into scans (id, scanner, created_at, name, status, pages, parent, part, parts, updated_at)"
            " values (?,?,?,?,?,?,?,?,?,?)",
            rows,
        )
        con.execute(
            "update scans set status='split', error=null, next_try=0, separation=?, updated_at=? where id=?",
            (_outcome(sid, "split", pages=len(pages), separators=separators, parts=len(parts)), now(), sid),
        )
        con.execute("commit")
    except BaseException:
        con.execute("rollback")
        raise
    shutil.rmtree(work, ignore_errors=True)
    log(f"scan {sid}: {len(pages)} page(s) separated into {len(parts)} document(s), {separators} separator page(s)")
    WAKE.set()


def finish_split() -> None:
    """A separated feed is done once all its documents are verified: its pages then follow the verified rule."""
    for r in db().execute("select id from scans where status='split'").fetchall():
        kids = db().execute("select status, verified_at from scans where parent=?", (r["id"],)).fetchall()
        if kids and all(k["status"] in ("verified", "purged") for k in kids):
            setv(r["id"], status="split-verified", verified_at=max(k["verified_at"] or now() for k in kids))


# --- manual duplex (D-202) -------------------------------------------------------------------------------------
# A session is a row of `duplex`, keyed by its first pass's feed id. States: waiting (for the second pass), merging
# (the assembled document is being filed), completed, recovery (every page kept; an administrator decides), filed
# (each pass filed as its own document), discarded (by an administrator). Feeds: the first pass is `duplex-front`
# and the second `duplex-back` until the session ends (`duplex-done`, then the usual retention).

DUPLEX_REASONS = (
    "expired", "page_count", "control_sheet", "unreadable", "same_side", "settings_changed", "back_incomplete",
    "sheet_position", "sheet_only", "held", "calibration_invalid",
)  # fmt: skip


def _epoch(iso: str) -> float:
    return dt.datetime.fromisoformat(iso).timestamp()


def _earlier_undecided(r: sqlite3.Row) -> bool:
    """An earlier feed of the same scanner still waits for its detector answer (decisions keep feed order)."""
    return bool(
        db().execute(
            "select 1 from scans where scanner=? and parent is null and (separate=1 or duplex=1)"
            " and status in ('scanned','separating') and (created_at < ? or (created_at = ? and id < ?)) limit 1",
            (r["scanner"], r["created_at"], r["created_at"], r["id"]),
        ).fetchone()
    )


def _waiting_for(r: sqlite3.Row):
    """The scanner's waiting session for which this feed is the second pass (it started in time), or None."""
    s = db().execute(
        "select * from duplex where scanner=? and state='waiting' and id < ? order by id desc limit 1",
        (r["scanner"], r["id"]),
    ).fetchone()
    if s is None or _epoch(r["created_at"]) > s["deadline"] + SETTLE_SECONDS:
        return None
    return s


def _session(sid: str, **kw) -> None:
    kw["updated_at"] = now()
    db().execute(f"update duplex set {', '.join(f'{k}=?' for k in kw)} where id=?", (*kw.values(), sid))


def _manifest(sid: str) -> list[dict]:
    with open(os.path.join(sdir(sid), "manifest.json"), encoding="utf-8") as f:
        return json.load(f)["pages"]


def duplex_front(r: sqlite3.Row, found: list[dict], manifest: list[dict], pages: list[str]) -> None:
    """A feed with the duplex sheet: a waiting session when the sheet is its first page and every other page is a
    document page; otherwise a session in recovery (nothing guessed, nothing filed)."""
    classes = [x.get("class") for x in found]
    sid = r["id"]
    with LOCK:
        c = CONFIG["scanners"].get(r["scanner"]) or {}
    fronts = [x for x in found[1:]]
    valid = classes[0] == "duplex" and len(classes) > 1 and all(k == "document" for k in classes[1:])
    reason = None
    if not valid:
        reason = "unreadable" if "uncertain" in classes else (
            "sheet_only" if len(classes) == 1
            else "control_sheet" if "separator" in classes or classes.count("duplex") > 1
            else "sheet_position")  # fmt: skip
    if valid:
        tmp = os.path.join(sdir(sid), ".fronts.json")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"thumbs": [x.get("thumb") or "" for x in fronts if not x.get("blank")]}, f)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, os.path.join(sdir(sid), "fronts.json"))
    wait = int(c.get("duplex_wait") or DUPLEX_WAIT)
    result = {"front_classes": classes, "calib": [[x.get("calib"), x.get("calib_turn")] for x in fronts]}
    con = db()
    con.execute("begin immediate")
    try:
        con.execute(
            "insert or ignore into duplex (id, scanner, state, front_pages, deadline, cfg, order_, rotation, reason,"
            " result, created_at, updated_at) values (?,?,?,?,?,?,?,?,?,?,?,?)",
            (sid, r["scanner"], "waiting" if valid else "recovery", len(pages) - 1 if valid else len(pages),
             (r["scanned_at"] or time.time()) + wait, c.get("config_rev"), c.get("duplex_order") or "reversed",
             int(c.get("duplex_rotation") or 0), reason, json.dumps(result), now(), now()),
        )  # fmt: skip
        con.execute(
            "update scans set status='duplex-front', session=?, next_try=0, error=null, updated_at=? where id=?",
            (sid, now(), sid),
        )
        con.execute("commit")
    except BaseException:
        con.execute("rollback")
        raise
    if valid:
        log(f"scan {sid}: duplex sheet, {len(pages) - 1} front page(s); waiting {wait} s for the second pass")
    else:
        log(f"scan {sid}: duplex sheet out of place ({reason}); kept for the administrator")


def _calibration(front: list, back: list[dict]) -> dict | None:
    """The order and turn of a second pass measured on the calibration set, or None if these are not its pages."""
    if not front or not all(n for n, _ in front) or not all(x.get("calib") for x in back):
        return None
    n = len(front)
    nums, turns = [x["calib"] for x in back], [x.get("calib_turn") or 0.0 for x in back]
    if n < 2 or [f[0] for f in front] != list(range(1, 2 * n, 2)):
        return {"ok": False}
    if nums == list(range(2 * n, 0, -2)):
        order = "reversed"
    elif nums == list(range(2, 2 * n + 1, 2)):
        order = "same"
    else:
        return {"ok": False}
    rel = [((b - (f[1] or 0.0)) + 180.0) % 360.0 - 180.0 for b, f in zip(turns, front, strict=False)]
    if all(abs(d) < 30 for d in rel):
        rotation = 0
    elif all(abs(d) > 150 for d in rel):
        rotation = 180
    else:
        return {"ok": False}
    return {"ok": True, "order": order, "rotation": rotation}


def duplex_back(r: sqlite3.Row, found: list[dict] | None, manifest: list[dict], pages: list[str]) -> None:
    """The second pass of a waiting session: assembled when every check holds, otherwise the session waits for an
    administrator with both passes kept."""
    s = _waiting_for(r)
    sid, fid = r["id"], s["id"]
    with LOCK:
        c = CONFIG["scanners"].get(r["scanner"]) or {}
    result = json.loads(s["result"] or "{}")
    reason, cal = None, None
    if found is None:
        reason = "unreadable"
    elif any(x.get("class") in ("separator", "duplex") for x in found):
        reason = "control_sheet"
    elif any(x.get("class") != "document" for x in found):
        reason = "unreadable"
    elif len(pages) != s["front_pages"]:
        reason = "page_count"
    elif (c.get("config_rev") or None) != (s["cfg"] or None):
        reason = "settings_changed"
    else:
        cal = _calibration(result.get("calib") or [], found)
        if cal is None:
            marked = [x for x in found if not x.get("blank")]
            same = [x for x in marked if _same_side(x)]
            if marked and len(same) * 2 >= len(marked):
                reason = "same_side"
        elif not cal["ok"]:
            reason = "calibration_invalid"
    result.update(back_pages=len(pages), same=[x.get("same") for x in found or []])
    con = db()
    con.execute("begin immediate")
    try:
        con.execute(
            "update scans set status='duplex-back', session=?, next_try=0, updated_at=? where id=?", (fid, now(), sid)
        )
        if reason:
            con.execute(
                "update duplex set state='recovery', back=?, reason=?, result=?, updated_at=? where id=? and state='waiting'",
                (sid, reason, json.dumps(result), now(), fid),
            )
        elif cal:  # the calibration set: measured, nothing filed
            result["calibration"] = cal
            con.execute(
                "update duplex set state='completed', back=?, result=?, updated_at=? where id=? and state='waiting'",
                (sid, json.dumps(result), now(), fid),
            )
            con.execute("update scans set status='duplex-done', verified_at=? where id in (?, ?)", (now(), fid, sid))
        else:
            con.execute(
                "update duplex set state='merging', back=?, result=?, updated_at=? where id=? and state='waiting'",
                (sid, json.dumps(result), now(), fid),
            )
        con.execute("commit")
    except BaseException:
        con.execute("rollback")
        raise
    if reason:
        log(f"scan {fid}: second pass {sid} not assembled ({reason}); both kept for the administrator")
    elif cal:
        log(f"scan {fid}: calibration measured: order {cal['order']}, turn {cal['rotation']}")
    else:
        assemble(fid)


def _same_side(x: dict) -> bool:
    best, other = x.get("same") or 0.0, x.get("same2")
    if other is None:
        return best >= SAME_SIDE_ALONE
    return best >= SAME_SIDE and best - other >= SAME_SIDE_MARGIN


def interleave(front: list[str], back: list[str], order: str, rotation: int) -> tuple[list[str], list[int]]:
    """Pages in reading order (front 1, back 1, front 2, ...) and the 1-based positions of back pages to turn."""
    if len(front) != len(back) or not front:
        raise ValueError("the passes differ in length")
    backs = list(reversed(back)) if order == "reversed" else list(back)
    out: list[str] = []
    turn: list[int] = []
    for f, b in zip(front, backs, strict=True):
        out.append(f)
        out.append(b)
        if rotation == 180:
            turn.append(len(out))
    return out, turn


def assemble(fid: str, force: bool = False) -> str:
    """One document from both passes (the duplex sheet left out), filed like any scan: `<first pass>-dx`."""
    s = db().execute("select * from duplex where id=?", (fid,)).fetchone()
    if s["state"] != "merging" and not force:
        raise RuntimeError("the session is not being assembled")
    f = db().execute("select * from scans where id=?", (fid,)).fetchone()
    fm, bm = _manifest(fid), _manifest(s["back"])
    fp, bp = _pages(fid), _pages(s["back"])
    if [m["name"] for m in fm] != fp or [m["name"] for m in bm] != bp:
        raise RuntimeError("a pass's pages changed in the spool")
    front = [(fid, m) for m in fm[1:]]  # page 1 is the duplex sheet
    back = [(s["back"], m) for m in bm]
    order, turn = interleave(list(range(len(front))), list(range(len(back))), s["order_"], s["rotation"])
    seq = []
    for k, i in enumerate(order):
        seq.append(front[i] if k % 2 == 0 else back[i])
    did = f"{fid}-dx"
    ddir = sdir(did)
    os.makedirs(ddir, mode=0o700, exist_ok=True)
    for j, (src, m) in enumerate(seq, 1):
        dst = os.path.join(ddir, f"p{j:04d}.jpg")
        if not (os.path.exists(dst) and sha256_of(dst) == m["sha256"]):
            tmp = dst + ".tmp"
            shutil.copyfile(os.path.join(sdir(src), m["name"]), tmp)
            os.replace(tmp, dst)
        if sha256_of(dst) != m["sha256"]:
            raise RuntimeError("an assembled page differs from its pass's page")
    con = db()
    con.execute("begin immediate")
    try:
        con.execute(
            "insert or ignore into scans (id, scanner, created_at, name, status, pages, parent, part, parts, rotate,"
            " cfg, session, updated_at) values (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (did, f["scanner"], f["created_at"], f["name"], "scanned", len(seq), fid, 1, 1, json.dumps(turn),
             s["cfg"], fid, now()),
        )  # fmt: skip
        con.execute("update duplex set state='merging', doc=?, updated_at=? where id=?", (did, now(), fid))
        con.execute("commit")
    except BaseException:
        con.execute("rollback")
        raise
    log(f"scan {fid}: duplex document assembled, {len(seq)} page(s) ({s['order_']}, turn {s['rotation']})")
    WAKE.set()
    return did


def duplex_tick() -> None:
    """Sessions past their waiting period, assembled documents filed or held."""
    for s in db().execute("select * from duplex where state='waiting'").fetchall():
        if time.time() <= s["deadline"] + SETTLE_SECONDS:
            continue
        cands = db().execute(
            "select id, status, created_at from scans where scanner=? and parent is null and id > ? order by id",
            (s["scanner"], s["id"]),
        ).fetchall()
        cands = [x for x in cands if _epoch(x["created_at"]) <= s["deadline"] + SETTLE_SECONDS]
        if any(x["status"] in ("scanning", "scanned", "separating") for x in cands):
            continue  # the second pass is being scanned or read: its decision ends the wait
        incomplete = next((x for x in cands if x["status"] == "incomplete"), None)
        reason = "back_incomplete" if incomplete else "expired"
        _session(s["id"], state="recovery", reason=reason, back=incomplete["id"] if incomplete else None)
        log(f"scan {s['id']}: no complete second pass ({reason}); first pass kept for the administrator")
    for s in db().execute("select * from duplex where state in ('merging','filed')").fetchall():
        if s["state"] == "merging" and not s["doc"]:
            try:
                assemble(s["id"])  # interrupted between the decision and the assembly
            except Exception as e:  # noqa: BLE001 - kept for the administrator
                _session(s["id"], state="recovery", reason="held", result=s["result"])
                log(f"scan {s['id']}: duplex assembly failed ({type(e).__name__}); kept")
            continue
        kids = db().execute("select status, verified_at from scans where parent=?", (s["id"],)).fetchall()
        if s["state"] == "merging" and any(k["status"] == "hold" for k in kids):
            _session(s["id"], state="recovery", reason="held")
            continue
        if kids and all(k["status"] in ("verified", "purged") for k in kids):
            at = max(k["verified_at"] or now() for k in kids)
            if s["state"] == "merging":
                _session(s["id"], state="completed")
            db().execute(
                "update scans set status='duplex-done', verified_at=?, updated_at=? where id in (?, ?)"
                " and status in ('duplex-front','duplex-back')",
                (at, now(), s["id"], s["back"] or ""),
            )
            if s["state"] == "merging":
                log(f"scan {s['id']}: duplex document verified in Drive")


def duplex_action(scanner: str, fid: str, action: str) -> dict:
    """An administrator's decision on a waiting or recovery session: file each pass as its own document, assemble
    anyway (same number of pages and no control sheet in the second pass), or discard both passes."""
    s = db().execute("select * from duplex where id=? and scanner=?", (fid, scanner)).fetchone()
    if s is None or s["state"] not in ("waiting", "recovery"):
        raise ValueError("no such session waiting for a decision")
    back = db().execute("select * from scans where id=?", (s["back"],)).fetchone() if s["back"] else None
    held = db().execute("select * from scans where id=?", (s["doc"],)).fetchone() if s["doc"] else None
    if action == "merge":
        if back is None or back["status"] != "duplex-back" or back["pages"] != s["front_pages"]:
            raise ValueError("the second pass does not have the first pass's pages")
        if s["reason"] not in ("same_side", "settings_changed", "held", "calibration_invalid"):
            raise ValueError("this session cannot be assembled")
        if held is not None:
            raise ValueError("already assembled")
        _session(fid, state="merging", reason=None)
        return {"session": fid, "doc": assemble(fid, force=True)}
    con = db()
    if action == "file":
        fr = db().execute("select * from scans where id=?", (fid,)).fetchone()
        res = json.loads(s["result"] or "{}")
        classes = res.get("front_classes") or []
        pages = _pages(fid)
        keep = [p for i, p in enumerate(pages) if i >= len(classes) or classes[i] != "duplex"]  # sheets left out
        cid = f"{fid}-f1"
        os.makedirs(sdir(cid), mode=0o700, exist_ok=True)
        for j, p in enumerate(keep, 1):
            dst = os.path.join(sdir(cid), f"p{j:04d}.jpg")
            if not os.path.exists(dst):
                shutil.copyfile(os.path.join(sdir(fid), p), dst + ".tmp")
                os.replace(dst + ".tmp", dst)
        con.execute("begin immediate")
        try:
            if keep:
                con.execute(
                    "insert or ignore into scans (id, scanner, created_at, name, status, pages, parent, part, parts,"
                    " session, updated_at) values (?,?,?,?,?,?,?,?,?,?,?)",
                    (cid, scanner, fr["created_at"], fr["name"], "scanned", len(keep), fid, 1, 1, fid, now()),
                )  # fmt: skip
            if back is not None and back["status"] == "duplex-back":
                con.execute(
                    "update scans set status='scanned', separate=0, duplex=0, next_try=0, updated_at=? where id=?",
                    (now(), back["id"]),
                )
            if held is not None and held["status"] == "hold":
                con.execute("update scans set status='discarded', updated_at=? where id=?", (now(), held["id"]))
            con.execute("update duplex set state='filed', updated_at=? where id=?", (now(), fid))
            con.execute("commit")
        except BaseException:
            con.execute("rollback")
            raise
        WAKE.set()
        log(f"scan {fid}: duplex session filed as separate documents (administrator)")
        return {"session": fid, "front_pages": len(keep), "back": bool(back and back["status"] == "duplex-back")}
    if action == "discard":
        ids = [fid] + ([back["id"]] if back is not None and back["status"] == "duplex-back" else [])
        ids += [held["id"]] if held is not None and held["status"] == "hold" else []
        con.execute("begin immediate")
        try:
            for i in ids:
                con.execute("update scans set status='discarded', updated_at=? where id=?", (now(), i))
            con.execute("update duplex set state='discarded', updated_at=? where id=?", (now(), fid))
            con.execute("commit")
        except BaseException:
            con.execute("rollback")
            raise
        for i in ids:
            shutil.rmtree(sdir(i), ignore_errors=True)
        log(f"scan {fid}: duplex session discarded by the administrator ({len(ids)} feed(s))")
        return {"session": fid, "discarded": len(ids)}
    raise ValueError("unknown action")


def duplex_sessions(scanner_id: str) -> list[dict]:
    """The latest sessions for the administration: states and counts only, never content."""
    st = STATE.get(scanner_id, {})
    out = []
    for s in db().execute(
        "select * from duplex where scanner=? order by id desc limit 5", (scanner_id,)
    ).fetchall():
        res = json.loads(s["result"] or "{}")
        state = s["state"]
        if state == "waiting":
            if st.get("scanning"):
                state = "scanning_back"
            elif db().execute(
                "select 1 from scans where scanner=? and parent is null and id > ? and status in ('scanned','separating')",
                (scanner_id, s["id"]),
            ).fetchone():
                state = "validating"
        cal = res.get("calibration") or {}
        out.append({
            "id": s["id"], "state": state, "reason": s["reason"], "front_pages": s["front_pages"],
            "back_pages": res.get("back_pages"), "at": s["updated_at"],
            "remaining": max(0, round(s["deadline"] - time.time())) if s["state"] == "waiting" else None,
            "order": s["order_"], "rotation": s["rotation"],
            "cal_ok": cal.get("ok"), "cal_order": cal.get("order"), "cal_rotation": cal.get("rotation"),
            "mergeable": s["state"] == "recovery" and s["reason"] in ("same_side", "settings_changed", "held",
                                                                       "calibration_invalid") and not s["doc"],
        })  # fmt: skip
    return out


def sha256_of(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while b := f.read(CHUNK):
            h.update(b)
    return h.hexdigest()


def tus_send(
    path: str,
    size: int,
    upload_id: str,
    ticket: str | None,
    token: str | None,
    sid: str,
) -> None:
    tus = {"Tus-Resumable": "1.0.0"}
    if not token:
        req = urllib.request.Request(
            TRANSFER + "/transfer/uploads/", method="POST", data=b"",
            headers={**tus, "Upload-Length": str(size), "Cloudy-Upload-Ticket": ticket},
        )  # fmt: skip
        with urllib.request.urlopen(req, timeout=30) as r:
            token = r.headers["Cloudy-Upload-Token"]
        setv(sid, tus_token=token)
    url = TRANSFER + "/transfer/uploads/" + upload_id
    head = urllib.request.Request(
        url, method="HEAD", headers={**tus, "Cloudy-Upload-Token": token}
    )
    with urllib.request.urlopen(head, timeout=30) as r:
        offset = int(r.headers.get("Upload-Offset", "0"))
    with open(path, "rb") as f:
        while offset < size:
            f.seek(offset)
            chunk = f.read(CHUNK)
            req = urllib.request.Request(
                url, method="PATCH", data=chunk,
                headers={**tus, "Cloudy-Upload-Token": token, "Content-Type": "application/offset+octet-stream",
                         "Upload-Offset": str(offset)},
            )  # fmt: skip
            with urllib.request.urlopen(req, timeout=300) as r:
                offset = int(r.headers.get("Upload-Offset", offset + len(chunk)))


def upload(r: sqlite3.Row, c: dict) -> None:
    sid, path, token = r["id"], os.path.join(sdir(r["id"]), "scan.pdf"), c["token"]
    if r["status"] == "ready" and r["cfg"] and r["cfg"] != c.get("config_rev"):
        # A duplex document is filed with the settings of its first pass, or not at all (D-202).
        setv(sid, status="hold", error="the scanner's settings changed during the duplex session")
        log(f"scan {sid}: HOLD, the scanner's settings changed during the duplex session (kept in the spool)")
        return
    if r["status"] == "uploading" and r["upload_id"]:
        try:
            u = core("GET", f"scanner/uploads/{r['upload_id']}", scanner_token=token)
            if u.get("node"):
                return verify(r, u["node"])
            if (
                u.get("state") in ("failed", "cancelled", "expired", "revoked")
                or not r["tus_token"]
            ):
                setv(sid, status="ready", upload_id=None, ticket=None, tus_token=None)
            else:
                tus_send(path, r["size"], r["upload_id"], None, r["tus_token"], sid)
                return finish(sid, r["upload_id"], token)
        except CoreError as e:
            if e.status != 404:
                raise
            setv(sid, status="ready", upload_id=None, ticket=None, tus_token=None)
        except urllib.error.HTTPError:
            setv(sid, status="ready", upload_id=None, ticket=None, tus_token=None)
        r = db().execute("select * from scans where id=?", (sid,)).fetchone()
    res = core(
        "POST", "scanner/uploads",
        {"name": r["name"], "size": r["size"], "sha256": r["sha256"], "pages": max(1, r["pages"] or 1),
         "ocr": "on-device" if (r["ocr"] or "").startswith("ok") else "none"},
        scanner_token=token,
    )  # fmt: skip
    if res.get("status") == "completed":
        return verify(
            r,
            {
                **res["node"],
                "parent_id": res.get("folder_id") or res["node"].get("parent_id"),
            },
        )
    setv(
        sid,
        status="uploading",
        upload_id=res["upload_id"],
        ticket=res["ticket"],
        tus_token=None,
        folder_id=res.get("folder_id"),
    )
    tus_send(path, r["size"], res["upload_id"], res["ticket"], None, sid)
    finish(sid, res["upload_id"], token)


def finish(sid: str, upload_id: str, token: str) -> None:
    end = time.time() + 600
    while time.time() < end:
        u = core("GET", f"scanner/uploads/{upload_id}", scanner_token=token)
        if u.get("node"):
            return verify(
                db().execute("select * from scans where id=?", (sid,)).fetchone(),
                u["node"],
            )
        if u.get("state") in ("failed", "cancelled", "expired", "revoked"):
            setv(sid, status="ready", upload_id=None, ticket=None, tus_token=None)
            raise RuntimeError(f"upload {u.get('state')}")
        time.sleep(1)
    raise RuntimeError("no Drive file after the upload (timeout)")


def verify(r: sqlite3.Row, node: dict) -> None:
    problems = []
    if node.get("trashed"):
        problems.append("in the trash")
    if node.get("size") is not None and int(node["size"]) != r["size"]:
        problems.append("size differs")
    if node.get("sha256") and node["sha256"] != r["sha256"]:
        problems.append("stored SHA-256 differs")
    if problems:
        setv(r["id"], status="hold", error="verification: " + "; ".join(problems))
        log(
            f"scan {r['id']}: HOLD, verification failed: {problems} (kept in the spool)"
        )
        return
    setv(
        r["id"],
        status="verified",
        verified_at=now(),
        node_id=node.get("id"),
        error=None,
        ticket=None,
        tus_token=None,
    )
    for p in os.listdir(sdir(r["id"])):
        if p != "scan.pdf":
            os.remove(os.path.join(sdir(r["id"]), p))
    log(f"scan {r['id']}: verified in Drive")


def housekeeping() -> None:
    for status, days in (
        ("verified", KEEP_VERIFIED_DAYS),
        ("incomplete", KEEP_INCOMPLETE_DAYS),
        ("split-verified", KEEP_VERIFIED_DAYS),  # a separated feed, all its documents verified (D-200)
        ("separators", KEEP_INCOMPLETE_DAYS),  # only separator sheets: kept as long as an incomplete feed
        ("duplex-done", KEEP_VERIFIED_DAYS),  # both passes of a filed duplex session (D-202)
    ):
        cutoff = (dt.datetime.now(dt.UTC) - dt.timedelta(days=days)).isoformat(
            timespec="seconds"
        )
        for r in (
            db()
            .execute(
                "select id from scans where status=? and coalesce(verified_at, created_at) < ?",
                (status, cutoff),
            )
            .fetchall()
        ):
            shutil.rmtree(sdir(r["id"]), ignore_errors=True)
            setv(r["id"], status={"verified": "purged", "split-verified": "split-purged",
                                  "duplex-done": "duplex-purged"}.get(status, "discarded"))  # fmt: skip
    # Detector copies left behind by an interrupted run (their feed has moved on).
    root = os.path.join(SPOOL, "separate")
    for d in os.listdir(root) if os.path.isdir(root) else ():
        row = db().execute("select status from scans where id=?", (d,)).fetchone()
        if not row or row["status"] != "separating":
            shutil.rmtree(os.path.join(root, d), ignore_errors=True)


def pipeline_loop() -> None:
    last_house = 0.0
    while not STOP.is_set():
        if time.time() - last_house > 3600:
            housekeeping()
            last_house = time.time()
        rows = (
            db()
            .execute(
                "select * from scans where status in ('scanned','separating','ready','uploading') and next_try <= ?"
                " order by created_at, id",
                (time.time(),),
            )
            .fetchall()
        )
        for r in rows:
            if STOP.is_set():
                break
            with LOCK:
                c = CONFIG["scanners"].get(r["scanner"])
            if not c:
                continue  # its scanner was removed: kept in the spool, never uploaded elsewhere
            try:
                if r["status"] == "scanned" and (r["separate"] or r["duplex"]) and not r["parent"]:
                    separate_request(r, c)
                elif r["status"] == "separating":
                    separate_result(r)
                elif r["status"] == "scanned":
                    ocr_request(r, c)
                else:
                    upload(r, c)
            except Exception as e:  # noqa: BLE001 - a scanner or network fault must never stop the worker
                n = r["attempts"] + 1
                delay = min(3600, 30 * 2 ** min(n, 7))
                msg = f"{type(e).__name__}: {str(e)[:250]}"
                if isinstance(e, urllib.error.HTTPError):
                    try:  # the problem code only (never a body with document data: these are API answers)
                        msg += (
                            " "
                            + str(json.loads(e.read(2048) or b"{}").get("code", ""))[
                                :60
                            ]
                        )
                    except ValueError:
                        pass
                setv(r["id"], attempts=n, next_try=time.time() + delay, error=msg)
                STATE.setdefault(r["scanner"], {})["last_error"] = f"{now()} {msg}"
                log(f"scan {r['id']}: {msg}; retry in {delay // 60} min (attempt {n})")
        try:
            finish_split()
        except Exception as e:  # noqa: BLE001 - a scanner or network fault must never stop the worker
            log(f"separated feeds: {type(e).__name__}")
        try:
            duplex_tick()
        except Exception as e:  # noqa: BLE001 - a scanner or network fault must never stop the worker
            log(f"duplex sessions: {type(e).__name__}: {str(e)[:120]}")
        WAKE.wait(5)
        WAKE.clear()


# --- administrator tasks ------------------------------------------------------------------------------------


def discover(network: str) -> dict:
    """eSCL scanners in a private IPv4 network of at most 256 addresses (ports 80 and 443, short timeouts)."""
    net = ipaddress.ip_network(network, strict=False)
    if net.version != 4 or not net.is_private or net.prefixlen < 24:
        return {"error": "not a small private network", "found": []}
    found: dict[str, dict] = {}

    def probe(host: str):
        for scheme in ("http", "https"):
            try:
                return capabilities(f"{scheme}://{host}", timeout=2, probe=True)
            except Exception:  # noqa: BLE001, S112 - a scanner or network fault must never stop the worker
                continue
        return None

    with concurrent.futures.ThreadPoolExecutor(max_workers=32) as pool:
        for caps in pool.map(probe, [str(h) for h in net.hosts()]):
            if caps and caps["uuid"] and caps["uuid"] not in found:
                found[caps["uuid"]] = caps
    return {
        "network": str(net),
        "found": sorted(found.values(), key=lambda c: c["address"]),
    }


def run_task(t: dict) -> None:
    try:
        if t["kind"] == "discover":
            result, ok = discover(t["args"]["network"]), True
        elif t["kind"] == "probe":
            address = t["args"]["address"]
            if not private_host(address):
                result, ok = {"error": "not a private address"}, False
            else:
                result, ok = capabilities(address, probe=True), True
        elif t["kind"] == "file_whole":
            r = db().execute(
                "select * from scans where id=? and scanner=? and status='separators'",
                (str(t["args"].get("batch", "")), t["scanner"]),
            ).fetchone()
            if not r:
                result, ok = {"error": "no such feed waiting"}, False
            else:
                file_whole(r, "manual", "the administrator's request")
                WAKE.set()
                result, ok = {"batch": r["id"], "pages": r["pages"]}, True
        elif t["kind"] in ("duplex_file", "duplex_merge", "duplex_discard"):
            try:
                result = duplex_action(t["scanner"], str(t["args"].get("session", "")), t["kind"][7:])
                ok = True
            except ValueError as e:
                result, ok = {"error": str(e)}, False
            WAKE.set()
        elif t["kind"] == "test":
            STATE.setdefault(t["scanner"], {})["trigger"] = t[
                "id"
            ]  # the feeder loop scans and reports
            return
        else:
            result, ok = {"error": "unknown task"}, False
    except Exception as e:  # noqa: BLE001 - a scanner or network fault must never stop the worker
        result, ok = {"error": f"{type(e).__name__}: {str(e)[:200]}"}, False
    RESULTS.append({"task": t["id"], "ok": ok, "result": result})


def report(scanner_id: str) -> dict:
    st = STATE.get(scanner_id, {})
    counts = dict(
        db()
        .execute(
            "select status, count(*) from scans where scanner=? group by status",
            (scanner_id,),
        )
        .fetchall()
    )
    return {
        "version": VERSION,
        "scanner": st.get("scanner"),
        "feeder": st.get("feeder"),
        "armed": st.get("armed"),
        "identity": st.get("identity"),
        "scanning": bool(st.get("scanning")),
        "pending": sum(counts.get(s, 0) for s in ("scanned", "separating", "ready", "uploading")),
        "hold": counts.get("hold", 0),
        "incomplete": counts.get("incomplete", 0),
        "verified": counts.get("verified", 0) + counts.get("purged", 0),
        "last_scan_at": st.get("last_scan_at"),
        "last_error": st.get("last_error"),
        "separators": counts.get("separators", 0),
        "batches": batches(scanner_id),
        "adf_duplex": st.get("adf_duplex"),
        "duplex": duplex_sessions(scanner_id),
        "duplex_waiting": db().execute(
            "select count(*) from duplex where scanner=? and state='waiting'", (scanner_id,)).fetchone()[0],
        "duplex_recovery": db().execute(
            "select count(*) from duplex where scanner=? and state='recovery'", (scanner_id,)).fetchone()[0],
    }


def batches(scanner_id: str) -> list[dict]:
    """The latest separated feeds (D-200) for the administration: outcome and counts only."""
    out = []
    for r in db().execute(
        "select id, separation from scans where scanner=? and parent is null and separation is not null"
        " order by created_at desc limit 5",
        (scanner_id,),
    ).fetchall():
        try:
            s = json.loads(r["separation"])
        except ValueError:
            continue
        out.append({"id": r["id"], **{k: s.get(k) for k in ("outcome", "at", "pages", "parts", "separators")}})
    return out


def ocr_age() -> int | None:
    """Seconds since the OCR service last signalled (its heartbeat file in the shared spool), or None."""
    try:
        return max(
            0, int(time.time() - os.stat(os.path.join(SPOOL, "ocr", ".alive")).st_mtime)
        )
    except OSError:
        return None


def sync_loop() -> None:
    threads: dict[str, threading.Thread] = {}
    wait = SYNC_SECONDS
    while not STOP.is_set():
        try:
            results = RESULTS[:]
            body = {
                "worker": socket.gethostname()[:64],
                "version": VERSION,
                "reports": [
                    {"id": i, "status": report(i)} for i in list(CONFIG["scanners"])
                ],
                "results": results,
            }
            age = ocr_age()
            if age is not None:
                body["ocr_age"] = age
            out = core("POST", "internal/scanners/sync", body)  # fmt: skip
            del RESULTS[: len(results)]
            # Integration off: no scanner, credential or task arrives, so every feeder loop ends and nothing on
            # the network is contacted; scans already in the spool wait there until it is on again.
            wait = min(
                60, max(SYNC_SECONDS, int(out.get("sync_seconds") or SYNC_SECONDS))
            )
            with LOCK:
                CONFIG["time_zone"] = out.get("time_zone") or "UTC"
                CONFIG["scanners"] = {s["id"]: s for s in out.get("scanners", [])}
            for sid in CONFIG["scanners"]:
                if sid not in threads or not threads[sid].is_alive():
                    threads[sid] = threading.Thread(
                        target=feeder_loop,
                        args=(sid,),
                        daemon=True,
                        name=f"feeder-{sid[:8]}",
                    )
                    threads[sid].start()
            for t in out.get("tasks", []):
                threading.Thread(target=run_task, args=(t,), daemon=True).start()
        except Exception as e:  # noqa: BLE001 - a scanner or network fault must never stop the worker
            log(f"sync with Cloudy failed: {type(e).__name__}: {str(e)[:200]}")
            wait = SYNC_SECONDS
        STOP.wait(wait)


def main() -> int:
    global SECRET
    SECRET = _secret()
    os.makedirs(os.path.join(SPOOL, "scans"), mode=0o700, exist_ok=True)
    os.makedirs(os.path.join(SPOOL, "ocr"), mode=0o700, exist_ok=True)
    os.makedirs(os.path.join(SPOOL, "separate"), mode=0o700, exist_ok=True)
    db()
    log(f"Cloudy scanner worker {VERSION} started")
    import signal

    signal.signal(signal.SIGTERM, lambda *_: STOP.set())
    threading.Thread(target=pipeline_loop, daemon=True, name="pipeline").start()
    sync_loop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
