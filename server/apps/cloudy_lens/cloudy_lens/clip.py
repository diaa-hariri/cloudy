"""Smart search: natural-language search of what photos show ("snow-covered mountains", "plage",
"قطة"), in any of the model's languages.

The cloudy-clip worker (tools/faces/cloudy_clip.py) runs SigLIP 2 ViT-B/16 (Google, Apache-2.0 weights;
the ONNX export Immich publishes as ViT-B-16-SigLIP2__webli) on each asset's upright preview and reports
a 768-number embedding. Embeddings live in `cloudy_lens_clip`, a MariaDB table with a VECTOR column and an
HNSW vector index (cosine), as Immich keeps its CLIP embeddings in Postgres with a vector index. A query
is embedded by the same worker's multilingual text encoder (called over the backend network, signed with
the service secret) and ranked by cosine distance together with the usual filters. Nothing leaves the
server, embeddings are never returned to clients, and each library is searched on its own.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import math
import time
import urllib.error
import urllib.request

import frappe
from cloudy_core.api.router import ApiError
from cloudy_core.apps import enabled as app_enabled
from frappe.utils import add_to_date, cint, flt, now_datetime

from cloudy_lens import lens_settings

MODEL = "ViT-B-16-SigLIP2__webli"
DIM = 768
SIGNATURE_BYTES = 32 * 32
TABLE = "cloudy_lens_clip"
MAX_ATTEMPTS = 3
LEASE_MINUTES = 15
SETTINGS_KEY = "cloudy_lens_clip"
WORKER_KEY = "cloudy:clip:worker"
QUERY_CACHE_SECONDS = 7 * 86400
DEFAULTS = {
	"enabled": True,
	"paused": False,
	# Results farther than this (cosine distance) are not shown; measured on a labelled benchmark (LENS.md).
	"max_distance": 0.93,
	# Worker: assets per claim, ONNX Runtime threads, seconds without work before a model is unloaded.
	"batch": 8,
	"threads": 2,
	"idle_unload": 300,
}
LIMITS = {
	"max_distance": (0.5, 1.2),
	"batch": (1, 32),
	"threads": (1, 4),
	"idle_unload": (30, 3600),
}
ELIGIBLE = """a.hidden = 0 and a.trashed = 0 and a.media_state = 'ready'
	and exists (select 1 from `tabCloudy Media Item` m where m.name = a.`blob` and find_in_set('preview', m.variants))"""


class Unavailable(Exception):
	"""The text encoder could not be reached (worker down or still loading)."""


# --- storage ----------------------------------------------------------------------------------------------


def ensure_table() -> None:
	"""The embeddings table (not a DocType: Frappe has no VECTOR field). Idempotent. Asset names are UUIDs:
	an ASCII key keeps within the 256-byte primary key a vector index allows."""
	frappe.db.sql_ddl(
		f"""create table if not exists `{TABLE}` (
			asset char(36) character set ascii collate ascii_general_ci not null primary key,
			owner_user varchar(140) not null,
			model varchar(64) not null,
			embedding vector({DIM}) not null,
			signature varbinary(1024) null,
			created datetime(6) not null,
			key owner_user (owner_user),
			vector index (embedding) m=16 distance=cosine
		) engine=InnoDB"""
	)
	if not frappe.db.sql(f"show columns from `{TABLE}` like 'signature'"):
		frappe.db.sql_ddl(f"alter table `{TABLE}` add column signature varbinary(1024) null after embedding")


def _vector(value: str) -> bytes | None:
	"""A reported embedding: base64 of 768 little-endian float32, finite and of unit length."""
	import numpy as np

	try:
		raw = base64.b64decode(value, validate=True)
	except ValueError:
		return None
	if len(raw) != DIM * 4:
		return None
	v = np.frombuffer(raw, dtype="<f4")
	if not np.isfinite(v).all() or abs(float(np.linalg.norm(v)) - 1.0) > 0.01:
		return None
	return raw


def _signature(value) -> bytes | None:
	"""A reported pixel signature: base64 of 32x32 grey levels."""
	try:
		raw = base64.b64decode(value or "", validate=True)
	except ValueError:
		return None
	return raw if len(raw) == SIGNATURE_BYTES else None


def queue_missing_signatures() -> int:
	"""Index again what was embedded before signatures existed (worker contract 1), once."""
	ids = [
		r[0]
		for r in frappe.db.sql(
			f"select c.asset from `{TABLE}` c join `tabLens Asset` a on a.name = c.asset where c.signature is null"
		)
	]
	for i in range(0, len(ids), 500):
		queue(ids=ids[i : i + 500], missing_only=False)
	return len(ids)


# --- settings ---------------------------------------------------------------------------------------------


def settings() -> dict:
	raw = frappe.db.get_global(SETTINGS_KEY)
	stored = json.loads(raw) if raw else {}
	return {**DEFAULTS, **{k: v for k, v in stored.items() if k in DEFAULTS}}


def save_settings(changes: dict) -> dict:
	current = settings()
	for key, value in changes.items():
		if key not in DEFAULTS:
			continue
		if isinstance(DEFAULTS[key], bool):
			current[key] = bool(value)
			continue
		low, high = LIMITS[key]
		value = float(value) if isinstance(DEFAULTS[key], float) else int(value)
		if not low <= value <= high:
			raise ApiError(
				400,
				"validation_error",
				"Invalid request",
				errors=[{"field": key, "message": f"between {low} and {high}"}],
			)
		current[key] = value
	lens_settings.save(SETTINGS_KEY, json.dumps(current))
	return current


# --- queueing ---------------------------------------------------------------------------------------------


def on_asset_ready(asset_id: str) -> None:
	"""New or re-made previews: embed the asset (again)."""
	if settings()["enabled"]:
		frappe.db.sql(
			f"""update `tabLens Asset` a set a.clip_state = 'pending', a.clip_attempts = 0, a.clip_error = null
			where a.name = %s and {ELIGIBLE}""",
			asset_id,
		)


def queue(user: str | None = None, ids: list[str] | None = None, missing_only: bool = True) -> int:
	where = [ELIGIBLE]
	params: dict = {}
	if user:
		where.append("a.owner_user = %(user)s")
		params["user"] = user
	if ids:
		where.append("a.name in %(ids)s")
		params["ids"] = tuple(ids)
	if missing_only:
		where.append("(a.clip_state is null or a.clip_state = '')")
	else:
		where.append("(a.clip_state is null or a.clip_state <> 'processing')")
	cond = " and ".join(where)
	count = cint(frappe.db.sql(f"select count(*) from `tabLens Asset` a where {cond}", params)[0][0])
	frappe.db.sql(
		f"""update `tabLens Asset` a set a.clip_state = 'pending', a.clip_attempts = 0, a.clip_error = null
		where {cond}""",
		params,
	)
	return count


def retry_failed() -> int:
	count = cint(frappe.db.count("Lens Asset", {"clip_state": "failed"}))
	frappe.db.sql(
		"""update `tabLens Asset` set clip_state = 'pending', clip_attempts = 0, clip_error = null
		where clip_state = 'failed'"""
	)
	return count


def forget_assets(asset_ids: list[str]) -> None:
	if asset_ids:
		frappe.db.sql(f"delete from `{TABLE}` where asset in %s", (tuple(asset_ids),))


def reset(user: str | None = None) -> int:
	"""Drop embeddings (of one library, or all) and embed again, for example after a model change."""
	if user:
		frappe.db.sql(f"delete from `{TABLE}` where owner_user = %s", user)
	else:
		frappe.db.sql(f"delete from `{TABLE}`")
	return queue(user=user, missing_only=False)


# --- worker protocol --------------------------------------------------------------------------------------


def _config(s: dict) -> dict:
	return {k: s[k] for k in ("threads", "idle_unload", "batch")} | {"model": MODEL}


def claim(b: dict) -> dict:
	"""Lease up to `batch` assets, most recently taken first."""
	from cloudy_core.storage import workers

	s = settings()
	stats = b.get("stats") or {}
	frappe.cache.set_value(WORKER_KEY, {**stats, "seen_at": time.time()}, expires_in_sec=600)
	allowed = workers.check_in(
		"clip", b.get("worker", ""), b.get("contract"), b.get("tasks"), stats.get("version", "")
	)
	# A storage migration, or Lens turned off (D-189): no work, and not an outdated worker.
	if workers.migrating() or not app_enabled("lens"):
		return {"jobs": [], "paused": True, "config": _config(s)}
	if "clip" not in allowed:
		return {"jobs": [], "paused": True, "outdated": True, "config": _config(s)}
	if not s["enabled"] or s["paused"]:
		return {"jobs": [], "paused": True, "config": _config(s)}
	now = now_datetime()
	rows = frappe.db.sql(
		"""select a.name, m.object_key from `tabLens Asset` a
		join `tabCloudy Media Item` m on m.name = a.`blob`
		where a.clip_attempts < %(max)s and a.hidden = 0 and a.trashed = 0 and find_in_set('preview', m.variants)
			and (a.clip_state = 'pending' or (a.clip_state = 'processing' and a.clip_leased_until < %(now)s))
		order by a.taken_at desc limit %(limit)s for update skip locked""",
		{"max": MAX_ATTEMPTS, "now": now, "limit": cint(s["batch"])},
		as_dict=True,
	)
	leased = add_to_date(now, minutes=LEASE_MINUTES)
	for r in rows:
		frappe.db.sql(
			"""update `tabLens Asset` set clip_state = 'processing', clip_leased_until = %s,
			clip_attempts = clip_attempts + 1 where name = %s""",
			(leased, r.name),
		)
	return {
		"jobs": [{"asset": r.name, "key": r.object_key, "task": "clip", "contract": 2} for r in rows],
		"paused": False,
		"config": _config(s),
	}


def report(b: dict) -> dict:
	"""Results of a batch: an embedding and pixel signature, or an error, per asset. New embeddings go on
	to duplicate detection."""
	accepted = 0
	users: set[str] = set()
	for item in (b.get("results") or [])[:64]:
		row = frappe.db.sql(
			"select name, owner_user, clip_state, clip_attempts from `tabLens Asset` where name = %s for update",
			item.get("asset"),
			as_dict=True,
		)
		if not row or row[0].clip_state != "processing":
			continue  # lease lost or the asset is gone
		a = row[0]
		vector = _vector(item["embedding"]) if item.get("embedding") else None
		sig = _signature(item.get("signature"))
		if vector is None or sig is None:
			final = bool(item.get("permanent")) or cint(a.clip_attempts) >= MAX_ATTEMPTS
			frappe.db.set_value(
				"Lens Asset",
				a.name,
				{
					"clip_state": "failed" if final else "pending",
					"clip_leased_until": None,
					"clip_error": str(item.get("error") or "invalid embedding or signature")[:300],
				},
				update_modified=False,
			)
			continue
		frappe.db.sql(
			f"""insert into `{TABLE}` (asset, owner_user, model, embedding, signature, created)
			values (%s, %s, %s, unhex(%s), unhex(%s), now(6))
			on duplicate key update owner_user = values(owner_user), model = values(model),
				embedding = values(embedding), signature = values(signature), created = values(created)""",
			(
				a.name,
				a.owner_user,
				MODEL,
				vector.hex(),
				sig.hex(),
			),  # hex: the driver would send raw bytes as text
		)
		frappe.db.set_value(
			"Lens Asset",
			a.name,
			{
				"clip_state": "done",
				"clip_leased_until": None,
				"clip_error": None,
				"clip_at": now_datetime(),
				"dup_state": "pending",
			},
			update_modified=False,
		)
		accepted += 1
		users.add(a.owner_user)
	if users:
		from cloudy_lens import dupes

		for user in users:
			dupes.schedule(user, detect=True)
	return {"accepted": accepted}


# --- queries ----------------------------------------------------------------------------------------------


def _worker_url() -> str:
	return (frappe.conf.get("cloudy_clip_url") or "http://clip:3003").rstrip("/")


def _signed(route: str, body: bytes) -> str:
	secret = frappe.conf.get("cloudy_transfer_service_secret")
	if not secret:
		raise Unavailable("service secret missing")
	ts = int(time.time())
	mac = hmac.new(
		base64.b64decode(secret),
		f"{ts}\nPOST\n{route}\n{hashlib.sha256(body).hexdigest()}".encode(),
		hashlib.sha256,
	).hexdigest()
	return f"v1:{ts}:{mac}"


def _call(route: str, payload: dict, timeout: float) -> dict:
	body = json.dumps(payload, separators=(",", ":")).encode()
	req = urllib.request.Request(
		f"{_worker_url()}/{route}",
		data=body,
		method="POST",
		headers={"Content-Type": "application/json", "X-Cloudy-Service": _signed(route, body)},
	)
	try:
		with urllib.request.urlopen(req, timeout=timeout) as r:
			return json.loads(r.read())
	except (urllib.error.URLError, OSError, ValueError) as e:
		raise Unavailable(str(e)[:200]) from None


def normalise(text: str) -> str:
	return " ".join((text or "").split())[:300]


def text_embedding(text: str) -> bytes:
	"""The query's embedding (float32 bytes), cached: the same words are only encoded once a week."""
	text = normalise(text)
	key = "cloudy:clip:q:" + hashlib.sha256(f"{MODEL}\n{text.lower()}".encode()).hexdigest()
	cached = frappe.cache.get_value(key)
	if isinstance(cached, bytes) and len(cached) == DIM * 4:
		return cached
	answer = _call("worker/clip/text", {"text": text}, timeout=30)
	vector = _vector(answer.get("embedding") or "")
	if vector is None:
		raise Unavailable("invalid answer")
	frappe.cache.set_value(key, vector, expires_in_sec=QUERY_CACHE_SECONDS)
	return vector


def warm() -> bool:
	"""Load the text encoder ahead of a query (the search box was focused). Never waits long."""
	try:
		_call("worker/clip/warm", {}, timeout=2)
		return True
	except Unavailable:
		return False


def indexed(user: str) -> int:
	rows = frappe.db.sql(
		f"select count(*) from `{TABLE}` where owner_user = %s and model = %s", (user, MODEL)
	)
	return cint(rows[0][0])


def similarity(distance: float) -> float:
	"""Cosine similarity from the distance, for logging and tests."""
	return 1.0 - flt(distance) if math.isfinite(flt(distance)) else 0.0


# --- administration ---------------------------------------------------------------------------------------


def admin_overview() -> dict:
	states = dict(
		frappe.db.sql(
			f"""select coalesce(nullif(a.clip_state, ''), 'new'), count(*) from `tabLens Asset` a
			where {ELIGIBLE} group by 1"""
		)
	)
	failed = frappe.db.sql(
		"""select a.name as id, a.owner_user as user, coalesce(nullif(u.full_name, ''), a.owner_user) as user_name,
			a.kind, a.clip_error as error, a.clip_attempts as attempts, a.modified
		from `tabLens Asset` a left join `tabUser` u on u.name = a.owner_user
		where a.clip_state = 'failed' order by a.modified desc limit 100""",
		as_dict=True,
	)
	libraries = frappe.db.sql(
		f"""select a.owner_user as user, coalesce(nullif(u.full_name, ''), a.owner_user) as user_name,
			sum(a.clip_state = 'done') as done, count(*) as total
		from `tabLens Asset` a left join `tabUser` u on u.name = a.owner_user
		where {ELIGIBLE} group by a.owner_user order by total desc""",
		as_dict=True,
	)
	table_bytes = frappe.db.sql(
		"""select coalesce(sum(data_length + index_length), 0) from information_schema.tables
		where table_schema = database() and table_name = %s""",
		TABLE,
	)[0][0]
	worker = frappe.cache.get_value(WORKER_KEY) or {}
	rate = frappe.db.sql(
		"select count(*) from `tabLens Asset` where clip_state = 'done' and clip_at > now() - interval 10 minute"
	)[0][0]
	return {
		"settings": settings(),
		"model": {
			"name": MODEL,
			"architecture": "SigLIP 2 ViT-B/16, 224 px (Google), ONNX export by Immich",
			"languages": "multilingual (English, French, Arabic and more)",
			"runtime": "ONNX Runtime, CPU",
			"embedding": DIM,
			"index": "MariaDB VECTOR with HNSW index (cosine)",
			"licence": "SigLIP 2 weights: Apache-2.0; runtime MIT; tokenizer Apache-2.0",
		},
		"states": {k: cint(v) for k, v in states.items()},
		"failed": [{**f, "attempts": cint(f.attempts)} for f in failed],
		"libraries": [{**r, "done": cint(r.done), "total": cint(r.total)} for r in libraries],
		"index_bytes": cint(table_bytes),
		"worker": {
			**{k: v for k, v in worker.items() if k != "seen_at"},
			"seen_at": worker.get("seen_at"),
			"online": bool(worker.get("seen_at")) and time.time() - flt(worker.get("seen_at")) < 120,
		},
		"per_minute": round(cint(rate) / 10, 1),
	}


def admin_action(action: str, b: dict) -> dict:
	user = b.get("user") or None
	if action == "retry":
		return {"count": retry_failed()}
	if action == "scan":
		return {"count": queue(user=user, missing_only=True)}
	if action == "reprocess":
		return {"count": queue(user=user, ids=b.get("ids") or None, missing_only=False)}
	if action == "reset":
		return {"count": reset(user)}
	raise ApiError(404, "not_found", "Not found")
