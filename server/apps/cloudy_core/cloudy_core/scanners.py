"""Integrated scanners (D-178, D-183): eSCL network scanners whose document feeder files searchable PDFs into a
Drive folder, set up in Administration, Scanners.

Core keeps the configuration and the latest status; the scanner worker, part of every installation, does the
scanning. Every few seconds the worker syncs (internal, service-signed): it reports each scanner's status and the
results of administrator tasks (discovery, probe, test scan) and receives the configuration. The integration is
off until an administrator turns it on (D-188): until then the sync hands out no scanner, credential or task, so
the worker neither scans nor touches the network, and only its heartbeat (with the OCR service's) is recorded. Each scanner
has its own integration credential, stored encrypted and never shown: it can only start uploads into that
scanner's destination (an account and a folder of its My Drive, created when needed) and read their result.

Nothing here knows a particular scanner, network or account: everything comes from the administrator.
"""

from __future__ import annotations

import hashlib
import hmac
import ipaddress
import json
import re
import secrets
import uuid

import frappe
from frappe.utils import add_to_date, cint, get_datetime, now_datetime
from frappe.utils.password import decrypt, encrypt

from cloudy_core.api.router import ApiError

TABLE = "cloudy_scanner"
TASKS = "cloudy_scanner_task"
SERVICE = "cloudy_scanner_service"
TOKEN_PREFIX = "cs1_"
RESOLUTIONS = (150, 200, 300, 600)
COLOR_MODES = ("RGB24", "Grayscale8")
OCR_LANGUAGES = ("fra", "eng", "deu", "ara", "ita", "spa")
NAMING = ("account", "off")
STALE_SECONDS = 60  # a status older than this: the worker is not running
SYNC_ACTIVE, SYNC_IDLE = 5, 30  # seconds between worker syncs, integration on / off
TASK_KINDS = ("discover", "probe", "test", "file_whole", "duplex_file", "duplex_merge", "duplex_discard")
DUPLEX_ACTIONS = ("file", "merge", "discard")  # an administrator's decision on a duplex session (D-202)
DUPLEX_ORDERS = (
	"reversed",
	"same",
)  # the second pass: last sheet first (a turned-over stack) or first sheet first
DUPLEX_ROTATIONS = (0, 180)
DUPLEX_WAIT = (30, 600)  # seconds the worker waits for the second pass
BATCH_ID = re.compile(r"\d{8}-\d{6}-[0-9a-f]{6}")  # a feed in the worker's spool (its scan id)
MAX_SCANNERS = 8
MAX_PAUSE_MINUTES = 7 * 24 * 60


def ensure_tables() -> None:
	frappe.db.sql_ddl(
		f"""create table if not exists `{TABLE}` (
			name char(36) character set ascii not null primary key,
			label varchar(80) not null,
			address varchar(255) not null,
			device_uuid varchar(64) not null,
			tls_sha256 char(64) character set ascii null,
			make_model varchar(140) null,
			owner_user varchar(140) not null,
			folder varchar(140) not null,
			resolution int not null default 300,
			color_mode varchar(16) not null default 'RGB24',
			ocr_languages varchar(64) not null default 'fra+eng+deu+ara',
			naming varchar(8) not null default 'account',
			state varchar(16) not null default 'active',
			paused_until datetime(6) null,
			token_hash char(64) character set ascii not null,
			token_secret text not null,
			status longtext null,
			status_at datetime(6) null,
			created datetime(6) not null,
			modified datetime(6) not null,
			key token (token_hash)
		) engine=InnoDB default charset=utf8mb4 collate=utf8mb4_unicode_ci"""
	)
	frappe.db.sql_ddl(
		f"alter table `{TABLE}` add column if not exists tls_sha256 char(64) character set ascii null"
	)
	# Separator sheets (D-200): off for every scanner unless an administrator turns it on.
	frappe.db.sql_ddl(f"alter table `{TABLE}` add column if not exists separation tinyint not null default 0")
	# Manual duplex with the QR control sheet (D-202): off for every scanner unless an administrator turns it on.
	for column, decl in (
		("duplex", "tinyint not null default 0"),
		("duplex_order", "varchar(8) not null default 'reversed'"),
		("duplex_rotation", "smallint not null default 0"),
		("duplex_wait", "smallint not null default 120"),
	):
		frappe.db.sql_ddl(f"alter table `{TABLE}` add column if not exists {column} {decl}")
	frappe.db.sql_ddl(
		f"""create table if not exists `{TASKS}` (
			name char(36) character set ascii not null primary key,
			kind varchar(16) not null,
			scanner varchar(36) null,
			args text null,
			state varchar(16) not null default 'pending',
			result longtext null,
			created datetime(6) not null,
			finished datetime(6) null,
			key waiting (state, created)
		) engine=InnoDB default charset=utf8mb4 collate=utf8mb4_unicode_ci"""
	)
	# One row: whether the integration is on (off by default: no row), who changed it and when.
	frappe.db.sql_ddl(
		f"""create table if not exists `{SERVICE}` (
			id tinyint not null primary key,
			enabled tinyint not null default 0,
			changed_by varchar(140) null,
			changed_at datetime(6) null
		) engine=InnoDB default charset=utf8mb4 collate=utf8mb4_unicode_ci"""
	)


def _invalid(field: str, message: str) -> ApiError:
	return ApiError(400, "validation_error", "Invalid request", errors=[{"field": field, "message": message}])


# --- validation ---------------------------------------------------------------------------------------------


# IPv4 link-local (cloud instance metadata lives at 169.254.169.254) and AWS's IPv6 metadata endpoint.
METADATA_NETS = (ipaddress.ip_network("169.254.0.0/16"), ipaddress.ip_network("fd00:ec2::254/128"))


def clean_address(value: str) -> str:
	"""http(s)://host[:port] of a scanner on a private network: an IP literal of a private, link-local or ULA
	range, or a host name (resolved by the worker, which refuses a public address)."""
	value = (value or "").strip().rstrip("/")
	if "://" not in value:
		value = "http://" + value
	m = re.fullmatch(r"(https?)://(\[[0-9a-fA-F:]+\]|[A-Za-z0-9.-]+)(?::(\d{1,5}))?", value)
	if not m:
		raise _invalid("address", "use an IP address or host name, for example 192.168.1.20")
	scheme, host, port = m.group(1), m.group(2), m.group(3)
	if port and not 0 < int(port) < 65536:
		raise _invalid("address", "invalid port")
	try:
		ip = ipaddress.ip_address(host.strip("[]"))
		ip = getattr(ip, "ipv4_mapped", None) or ip  # ::ffff:a.b.c.d is checked as a.b.c.d
		if not (ip.is_private or ip.is_link_local) or ip.is_loopback or ip.is_multicast or ip.is_unspecified:
			raise _invalid("address", "the scanner must be on a private network")
		if any(ip in net for net in METADATA_NETS):  # cloud instance metadata, never a scanner
			raise _invalid("address", "the scanner must be on a private network")
	except ValueError:
		if host.lower() in ("localhost",) or host.startswith("-") or ".." in host:
			raise _invalid("address", "invalid host name") from None
	return f"{scheme}://{host}" + (f":{port}" if port else "")


def clean_network(value: str) -> str:
	"""A private IPv4 network of at most 256 addresses to search for scanners."""
	try:
		net = ipaddress.ip_network((value or "").strip(), strict=False)
	except ValueError:
		raise _invalid("network", "use a network such as 192.168.1.0/24") from None
	if net.version != 4 or not net.is_private or net.is_loopback or net.prefixlen < 24:
		raise _invalid("network", "a private IPv4 network of at most 256 addresses (/24 or smaller)")
	return str(net)


def _languages(value: str) -> str:
	parts = [p for p in re.split(r"[+, ]+", value or "") if p]
	if not parts or any(p not in OCR_LANGUAGES for p in parts) or len(set(parts)) != len(parts):
		raise _invalid("ocr_languages", "choose from " + ", ".join(OCR_LANGUAGES))
	return "+".join(parts)


def _account(email: str) -> str:
	user = frappe.db.get_value("User", {"name": (email or "").strip(), "enabled": 1})
	if not user or not frappe.db.exists("Cloudy Account", {"user": user}):
		raise _invalid("account", "no Cloudy account with this address")
	if "Drive User" not in frappe.get_roles(user):
		raise _invalid("account", "this account has no access to Drive")
	return user


def _folder(value: str) -> str:
	parts = [p.strip() for p in (value or "").split("/") if p.strip()]
	if not parts or len(parts) > 4 or any(p in (".", "..") or len(p) > 100 for p in parts):
		raise _invalid("folder", "a folder of My Drive, for example Scans or Documents/Scans")
	return "/".join(parts)


# --- credential ---------------------------------------------------------------------------------------------


def _hash(token: str) -> str:
	return hashlib.sha256(token.encode()).hexdigest()


def _new_token() -> tuple[str, str, str]:
	token = TOKEN_PREFIX + secrets.token_urlsafe(32)
	return token, _hash(token), encrypt(token)


def scanner_for_token(header: str | None) -> frappe._dict:
	"""The scanner an `X-Cloudy-Scanner: cs1_…` credential belongs to (removed scanners and rotated credentials
	are refused)."""
	token = (header or "").strip()
	if not token.startswith(TOKEN_PREFIX) or len(token) > 100:
		raise ApiError(401, "authentication_required", "Scanner credential required")
	ensure_tables()
	rows = frappe.db.sql(f"select * from `{TABLE}` where token_hash = %s", _hash(token), as_dict=True)
	if not rows or not hmac.compare_digest(rows[0].token_hash, _hash(token)):
		raise ApiError(401, "authentication_required", "Unknown or revoked scanner credential")
	return rows[0]


# --- administration -----------------------------------------------------------------------------------------


def _view(r) -> dict:
	try:
		status = json.loads(r.status or "null")
	except ValueError:
		status = None
	at = get_datetime(r.status_at) if r.status_at else None
	online = bool(at and (now_datetime() - at).total_seconds() < STALE_SECONDS)
	paused = r.state == "paused" and (not r.paused_until or get_datetime(r.paused_until) > now_datetime())
	return {
		"id": r.name,
		"label": r.label,
		"address": r.address,
		"device_uuid": r.device_uuid,
		"make_model": r.make_model,
		"account": r.owner_user,
		"folder": r.folder,
		"resolution": cint(r.resolution),
		"color_mode": r.color_mode,
		"ocr_languages": r.ocr_languages,
		"naming": r.naming,
		"separation": bool(cint(r.separation)),
		"duplex": bool(cint(r.duplex)),
		"duplex_order": r.duplex_order or "reversed",
		"duplex_rotation": cint(r.duplex_rotation),
		"duplex_wait": cint(r.duplex_wait) or 120,
		"state": "paused" if paused else ("active" if r.state == "paused" else r.state),
		"paused_until": r.paused_until if paused else None,
		"worker_online": online,
		"status": status if online else None,
		"status_at": r.status_at,
		"created": r.created,
	}


def list_scanners() -> dict:
	ensure_tables()
	rows = frappe.db.sql(f"select * from `{TABLE}` order by created", as_dict=True)
	service = service_status()
	return {
		"scanners": [_view(r) for r in rows],
		"worker_online": service["worker"]["online"],
		"service": service,
	}


# The worker's heartbeat: a cache key that expires (immediate and outside transactions, unlike site defaults,
# whose cache a concurrent request can refill with the previous value before the writer commits). It holds
# the worker's version, the time of its last sync and how long ago the OCR service last signalled.
HEARTBEAT = "cloudy_scanner_worker_seen"


def _heartbeat() -> dict | None:
	raw = frappe.cache.get_value(HEARTBEAT)
	if not raw:
		return None
	try:
		beat = json.loads(raw) if isinstance(raw, str) else raw
	except ValueError:
		beat = None
	return beat if isinstance(beat, dict) else {}


def worker_online() -> bool:
	return _heartbeat() is not None


def mark_worker_seen(seen: bool = True, version: str | None = None, ocr_age: int | None = None) -> None:
	if seen:
		beat = {"version": (version or "")[:32] or None, "at": str(now_datetime()), "ocr_age": ocr_age}
		frappe.cache.set_value(HEARTBEAT, json.dumps(beat), expires_in_sec=STALE_SECONDS)
	else:
		frappe.cache.delete_value(HEARTBEAT)


def integration() -> dict:
	ensure_tables()
	rows = frappe.db.sql(
		f"select enabled, changed_by, changed_at from `{SERVICE}` where id = 1", as_dict=True
	)
	r = rows[0] if rows else frappe._dict(enabled=0, changed_by=None, changed_at=None)
	return {"enabled": bool(cint(r.enabled)), "changed_by": r.changed_by, "changed_at": r.changed_at}


def integration_enabled() -> bool:
	return integration()["enabled"]


def service_status() -> dict:
	"""What the administration shows: the switch, the worker and the OCR service (both part of every install)."""
	beat = _heartbeat()
	ocr_age = beat.get("ocr_age") if beat else None
	return {
		**integration(),
		"worker": {
			"online": beat is not None,
			"version": beat.get("version") if beat else None,
			"seen_at": get_datetime(beat["at"]) if beat and beat.get("at") else None,
		},
		"ocr": {"online": isinstance(ocr_age, int) and 0 <= ocr_age < STALE_SECONDS * 2},
	}


def set_integration(actor: str, enabled: bool) -> dict:
	"""Turn the integration on or off (audited). Off: the worker stops every scanner at its next sync, discovery
	and tests are refused, and waiting tasks end; scanners keep their settings, scans not yet filed stay queued."""
	ensure_tables()
	before = integration_enabled()
	frappe.db.sql(
		f"""insert into `{SERVICE}` (id, enabled, changed_by, changed_at) values (1, %s, %s, %s)
		on duplicate key update enabled = values(enabled), changed_by = values(changed_by),
		changed_at = values(changed_at)""",
		(1 if enabled else 0, actor, now_datetime()),
	)
	if not enabled:
		frappe.db.sql(
			f"""update `{TASKS}` set state = 'failed', result = %s, finished = %s
			where state in ('pending', 'running')""",
			(json.dumps({"error": "integration off"}), now_datetime()),
		)
	if before != bool(enabled):
		_audit(
			actor, "scanner.integration_enabled" if enabled else "scanner.integration_disabled", "integration"
		)
	return service_status()


def get_scanner(scanner_id: str, lock: bool = False) -> frappe._dict:
	ensure_tables()
	rows = frappe.db.sql(
		f"select * from `{TABLE}` where name = %s" + (" for update" if lock else ""), scanner_id, as_dict=True
	)
	if not rows:
		raise ApiError(404, "not_found", "No such scanner")
	return rows[0]


def create(actor: str, b: dict) -> dict:
	ensure_tables()
	if frappe.db.sql(f"select count(*) from `{TABLE}`")[0][0] >= MAX_SCANNERS:
		raise ApiError(409, "too_many_scanners", f"At most {MAX_SCANNERS} scanners")
	device = (b.get("device_uuid") or "").strip().lower()
	if not re.fullmatch(r"[0-9a-f-]{8,64}", device):
		raise _invalid("device_uuid", "the scanner's identity (probe the address first)")
	address = clean_address(b.get("address"))
	pin = (b.get("tls_sha256") or "").strip().lower() or None
	if address.startswith("https://") and not (pin and re.fullmatch(r"[0-9a-f]{64}", pin)):
		raise _invalid("tls_sha256", "the scanner's certificate (probe the address first)")
	if frappe.db.sql(f"select 1 from `{TABLE}` where device_uuid = %s", device):
		raise ApiError(409, "scanner_exists", "This scanner is already set up")
	token, digest, secret = _new_token()
	now = now_datetime()
	scanner_id = str(uuid.uuid4())
	frappe.db.sql(
		f"""insert into `{TABLE}` (name, label, address, device_uuid, make_model, owner_user, folder, resolution,
			color_mode, ocr_languages, naming, separation, duplex, duplex_order, duplex_rotation, duplex_wait, state,
			token_hash, token_secret, created, modified, tls_sha256)
		values (%(name)s, %(label)s, %(address)s, %(uuid)s, %(model)s, %(user)s, %(folder)s, %(res)s, %(color)s,
			%(langs)s, %(naming)s, %(separation)s, %(duplex)s, %(duplex_order)s, %(duplex_rotation)s, %(duplex_wait)s,
			'active', %(hash)s, %(secret)s, %(now)s, %(now)s, %(pin)s)""",
		{
			"name": scanner_id,
			"label": _label(b.get("label") or b.get("make_model") or "Scanner"),
			"address": address,
			"pin": pin if address.startswith("https://") else None,
			"uuid": device,
			"model": (b.get("make_model") or "")[:140] or None,
			"user": _account(b.get("account")),
			"folder": _folder(b.get("folder") or "Scans"),
			"res": _choice("resolution", cint(b.get("resolution") or 300), RESOLUTIONS),
			"color": _choice("color_mode", b.get("color_mode") or "RGB24", COLOR_MODES),
			"langs": _languages(b.get("ocr_languages") or "fra+eng+deu+ara"),
			"naming": _choice("naming", b.get("naming") or "account", NAMING),
			"separation": _flag("separation", b.get("separation", False)),
			"duplex": _flag("duplex", b.get("duplex", False)),
			"duplex_order": _choice("duplex_order", b.get("duplex_order") or "reversed", DUPLEX_ORDERS),
			"duplex_rotation": _choice(
				"duplex_rotation", cint(b.get("duplex_rotation") or 0), DUPLEX_ROTATIONS
			),
			"duplex_wait": _wait(b.get("duplex_wait", 120)),
			"hash": digest,
			"secret": secret,
			"now": now,
		},
	)
	del token  # delivered to the worker only, through sync
	_audit(actor, "scanner.created", scanner_id)
	return _view(get_scanner(scanner_id))


def _label(value: str) -> str:
	label = " ".join(str(value).split())[:80]
	if not label:
		raise _invalid("label", "is required")
	return label


def _flag(field, value) -> int:
	if not isinstance(value, bool):
		raise _invalid(field, "must be true or false")
	return int(value)


def _wait(value) -> int:
	if isinstance(value, bool) or not isinstance(value, int) or not DUPLEX_WAIT[0] <= value <= DUPLEX_WAIT[1]:
		raise _invalid("duplex_wait", f"between {DUPLEX_WAIT[0]} and {DUPLEX_WAIT[1]} seconds")
	return value


def _choice(field, value, allowed):
	if value not in allowed:
		raise _invalid(field, "must be one of: " + ", ".join(str(a) for a in allowed))
	return value


def update(actor: str, scanner_id: str, b: dict) -> dict:
	r = get_scanner(scanner_id, lock=True)
	values = {}
	if "label" in b:
		values["label"] = _label(b["label"])
	if "address" in b:
		values["address"] = clean_address(b["address"])
		pin = (b.get("tls_sha256") or "").strip().lower() or None
		if values["address"].startswith("https://") and not (pin and re.fullmatch(r"[0-9a-f]{64}", pin)):
			raise _invalid("tls_sha256", "the scanner's certificate (probe the new address first)")
		values["tls_sha256"] = pin if values["address"].startswith("https://") else None
	if "account" in b:
		values["owner_user"] = _account(b["account"])
	if "folder" in b:
		values["folder"] = _folder(b["folder"])
	if "resolution" in b:
		values["resolution"] = _choice("resolution", cint(b["resolution"]), RESOLUTIONS)
	if "color_mode" in b:
		values["color_mode"] = _choice("color_mode", b["color_mode"], COLOR_MODES)
	if "ocr_languages" in b:
		values["ocr_languages"] = _languages(b["ocr_languages"])
	if "naming" in b:
		values["naming"] = _choice("naming", b["naming"], NAMING)
	if "separation" in b:
		values["separation"] = _flag("separation", b["separation"])
	if "duplex" in b:
		values["duplex"] = _flag("duplex", b["duplex"])
	if "duplex_order" in b:
		values["duplex_order"] = _choice("duplex_order", b["duplex_order"], DUPLEX_ORDERS)
	if "duplex_rotation" in b:
		values["duplex_rotation"] = _choice("duplex_rotation", cint(b["duplex_rotation"]), DUPLEX_ROTATIONS)
	if "duplex_wait" in b:
		values["duplex_wait"] = _wait(b["duplex_wait"])
	if values:
		values["modified"] = now_datetime()
		sets = ", ".join(f"`{k}` = %({k})s" for k in values)
		frappe.db.sql(f"update `{TABLE}` set {sets} where name = %(id)s", {**values, "id": r.name})
		_audit(actor, "scanner.updated", r.name, fields=sorted(k for k in values if k != "modified"))
	return _view(get_scanner(scanner_id))


def set_state(actor: str, scanner_id: str, action: str, minutes: int | None = None) -> dict:
	r = get_scanner(scanner_id, lock=True)
	if action == "pause":
		until = None
		if minutes:
			if not 0 < int(minutes) <= MAX_PAUSE_MINUTES:
				raise _invalid("minutes", f"between 1 and {MAX_PAUSE_MINUTES}")
			until = add_to_date(now_datetime(), minutes=int(minutes))
		state, paused_until = "paused", until
	elif action in ("resume", "enable"):
		state, paused_until = "active", None
	elif action == "disable":
		state, paused_until = "disabled", None
	else:
		raise _invalid("action", "unknown")
	frappe.db.sql(
		f"update `{TABLE}` set state = %s, paused_until = %s, modified = %s where name = %s",
		(state, paused_until, now_datetime(), r.name),
	)
	_audit(actor, f"scanner.{action}", r.name)
	return _view(get_scanner(scanner_id))


def rotate_credential(actor: str, scanner_id: str) -> dict:
	r = get_scanner(scanner_id, lock=True)
	_token, digest, secret = _new_token()
	frappe.db.sql(
		f"update `{TABLE}` set token_hash = %s, token_secret = %s, modified = %s where name = %s",
		(digest, secret, now_datetime(), r.name),
	)
	_audit(actor, "scanner.credential_rotated", r.name)
	return _view(get_scanner(scanner_id))


def remove(actor: str, scanner_id: str) -> None:
	r = get_scanner(scanner_id, lock=True)
	frappe.db.sql(f"delete from `{TABLE}` where name = %s", r.name)  # its credential goes with it
	frappe.db.sql(f"delete from `{TASKS}` where scanner = %s and state = 'pending'", r.name)
	_audit(actor, "scanner.removed", r.name)


def _audit(actor: str, action: str, scanner_id: str, **detail) -> None:
	try:
		from cloudy_core import audit

		audit.record(action, actor=actor, subject=scanner_id, **detail)
	except Exception:
		frappe.log_error(title=f"Cloudy audit {action} failed")


# --- tasks (discovery, probe, test scan) -------------------------------------------------------------------


def start_task(kind: str, args: dict, scanner_id: str | None = None) -> dict:
	ensure_tables()
	if kind == "discover":
		args = {"network": clean_network(args.get("network"))}
	elif kind == "probe":
		args = {"address": clean_address(args.get("address"))}
	elif kind == "test":
		get_scanner(scanner_id)
		args = {}
	elif kind == "file_whole":  # a feed of separator sheets only, filed as one document (D-200)
		get_scanner(scanner_id)
		batch = str(args.get("batch") or "")
		if not BATCH_ID.fullmatch(batch):
			raise _invalid("batch", "a feed of this scanner")
		args = {"batch": batch}
	elif kind in ("duplex_file", "duplex_merge", "duplex_discard"):  # a duplex session's decision (D-202)
		get_scanner(scanner_id)
		session = str(args.get("session") or "")
		if not BATCH_ID.fullmatch(session):
			raise _invalid("session", "a duplex session of this scanner")
		args = {"session": session}
	else:
		raise _invalid("kind", "unknown")
	if not integration_enabled():
		raise ApiError(409, "scanner_integration_off", "The scanner integration is off")
	if not worker_online():
		raise ApiError(409, "scanner_worker_offline", "The scanner service is not running")
	task_id = str(uuid.uuid4())
	frappe.db.sql(
		f"insert into `{TASKS}` (name, kind, scanner, args, created) values (%s, %s, %s, %s, %s)",
		(task_id, kind, scanner_id, json.dumps(args), now_datetime()),
	)
	return task(task_id)


def task(task_id: str) -> dict:
	ensure_tables()
	rows = frappe.db.sql(f"select * from `{TASKS}` where name = %s", task_id, as_dict=True)
	if not rows:
		raise ApiError(404, "not_found", "No such task")
	r = rows[0]
	if r.state in ("pending", "running") and (now_datetime() - get_datetime(r.created)).total_seconds() > 300:
		r.state, r.result = "failed", json.dumps({"error": "timeout"})
	return {
		"id": r.name,
		"kind": r.kind,
		"state": r.state,
		"result": json.loads(r.result) if r.result else None,
		"created": r.created,
	}


# --- the worker --------------------------------------------------------------------------------------------


def _bounded(value, depth=0):
	"""A worker-reported value kept small: strings, numbers, booleans, short lists and maps."""
	if depth > 3:
		return None
	if isinstance(value, bool | int | float) or value is None:
		return value
	if isinstance(value, str):
		return value[:300]
	if isinstance(value, list):
		return [_bounded(v, depth + 1) for v in value[:50]]
	if isinstance(value, dict):
		return {str(k)[:40]: _bounded(v, depth + 1) for k, v in list(value.items())[:40]}
	return None


def sync(b: dict) -> dict:
	"""The worker's heartbeat: statuses and task results in, configuration and pending tasks out. With the
	integration off only the heartbeat is kept: no scanner, credential or task goes out."""
	ensure_tables()
	now = now_datetime()
	ocr_age = b.get("ocr_age")
	mark_worker_seen(
		version=str(b.get("version") or ""), ocr_age=ocr_age if isinstance(ocr_age, int) else None
	)
	from cloudy_core.timeutil import system_zone

	if not integration_enabled():
		return {
			"enabled": False,
			"sync_seconds": SYNC_IDLE,
			"time_zone": str(system_zone()),
			"scanners": [],
			"tasks": [],
		}
	for report in (b.get("reports") or [])[:MAX_SCANNERS]:
		frappe.db.sql(
			f"update `{TABLE}` set status = %s, status_at = %s where name = %s",
			(json.dumps(_bounded(report.get("status") or {})), now, str(report.get("id"))[:36]),
		)
	for res in (b.get("results") or [])[:20]:
		frappe.db.sql(
			f"""update `{TASKS}` set state = %s, result = %s, finished = %s
			where name = %s and state in ('pending', 'running')""",
			(
				"done" if res.get("ok") else "failed",
				json.dumps(_bounded(res.get("result") or {})),
				now,
				str(res.get("task"))[:36],
			),
		)
	frappe.db.sql(
		f"""update `{TABLE}` set state = 'active', paused_until = null
		where state = 'paused' and paused_until is not null and paused_until <= %s""",
		now,
	)
	tasks = frappe.db.sql(
		f"""select name, kind, scanner, args from `{TASKS}` where state = 'pending'
		and created > %s order by created limit 5""",
		add_to_date(now, minutes=-5),
		as_dict=True,
	)
	for t in tasks:
		frappe.db.sql(f"update `{TASKS}` set state = 'running' where name = %s", t.name)
	frappe.db.sql(f"delete from `{TASKS}` where created < %s", add_to_date(now, days=-1))
	rows = frappe.db.sql(f"select * from `{TABLE}` order by created", as_dict=True)
	return {
		"enabled": True,
		"sync_seconds": SYNC_ACTIVE,
		"time_zone": str(system_zone()),
		"scanners": [
			{
				"id": r.name,
				"label": r.label,
				"address": r.address,
				"device_uuid": r.device_uuid,
				"tls_sha256": r.tls_sha256,
				"resolution": cint(r.resolution),
				"color_mode": r.color_mode,
				"ocr_languages": r.ocr_languages,
				"separation": bool(cint(r.separation)),
				"duplex": bool(cint(r.duplex)),
				"duplex_order": r.duplex_order or "reversed",
				"duplex_rotation": cint(r.duplex_rotation),
				"duplex_wait": cint(r.duplex_wait) or 120,
				"config_rev": config_rev(r),
				"state": r.state,
				"token": decrypt(r.token_secret),
			}
			for r in rows
		],
		"tasks": [
			{"id": t.name, "kind": t.kind, "scanner": t.scanner, "args": json.loads(t.args or "{}")}
			for t in tasks
		],
	}


def config_rev(r) -> str:
	"""A fingerprint of what a scan is filed with (account, folder, quality, languages, naming, duplex calibration):
	a duplex session must end with the settings it started with (D-202). Carries no readable value."""
	parts = (r.owner_user, r.folder, cint(r.resolution), r.color_mode, r.ocr_languages, r.naming,
		r.duplex_order or "reversed", cint(r.duplex_rotation))  # fmt: skip
	return hashlib.sha256("\x1f".join(str(x) for x in parts).encode()).hexdigest()[:16]


# --- uploads with a scanner's credential ------------------------------------------------------------------


def start_upload(scanner, b: dict) -> dict:
	"""A ticket for one scanned PDF into the scanner's destination (the app's `cloudy_scanner_upload` hook)."""
	if scanner.state == "disabled":
		raise ApiError(403, "scanner_disabled", "This scanner is disabled")
	hooks = frappe.get_hooks("cloudy_scanner_upload")
	if not hooks:
		raise ApiError(503, "app_unavailable", "Drive is not installed")
	return frappe.get_attr(hooks[-1])(
		scanner.owner_user,
		scanner.folder,
		{
			"name": b["name"],
			"size": cint(b["size"]),
			"sha256": b.get("sha256"),
			"pages": cint(b.get("pages")) or None,
			"ocr": b.get("ocr"),
			"naming": scanner.naming,
		},
	)


def upload_result(scanner, upload_id: str) -> dict:
	hooks = frappe.get_hooks("cloudy_scanner_upload_result")
	return frappe.get_attr(hooks[-1])(scanner.owner_user, upload_id)
