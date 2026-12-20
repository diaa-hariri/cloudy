"""Library imports (for example from Immich) through Cloudy's own storage path.

An import tool, authenticated as a Cloudy service, asks for one ticket per source item, sends the bytes
through cloudy-transfer (which verifies the SHA-256 at commit) and links albums and Live Photos at the
end. Every step is idempotent: an item is identified by its `source` per library, so an interrupted
import resumes where it stopped and never creates an asset twice.
"""

from __future__ import annotations

import re
import time

import frappe
from cloudy_core.api.router import ApiError
from frappe.utils import add_to_date, cint, now_datetime

from cloudy_lens import lens, placement

SOURCE = re.compile(r"^[a-z]{2,16}:[A-Za-z0-9._-]{1,64}$")
MAX_BATCH = 1000


def _user(user: str) -> str:
	from cloudy_core.identity import accounts

	if (
		not accounts.user_exists(user)
		or not accounts.can_sign_in(user)
		or not accounts.access(user)["apps"].get("lens")
	):
		raise ApiError(404, "not_found", "No active Lens account with this address")
	return user


def _source(value: str) -> str:
	if not isinstance(value, str) or not SOURCE.match(value):
		raise ApiError(
			400, "validation_error", "Invalid request", errors=[{"field": "source", "message": "invalid"}]
		)
	return value


def start(b: dict) -> dict:
	"""The state of one source item: already imported, a duplicate of existing content, or a ticket."""
	from cloudy_core.api.storage import clean_content_type
	from cloudy_core.identity import accounts
	from cloudy_core.storage import engine, media
	from cloudy_core.timeutil import to_system

	user, source = _user(b["user"]), _source(b["source"])
	done = frappe.db.get_value("Lens Asset", {"owner_user": user, "source": source}, "name")
	if done:
		return {"status": "done", "asset": done}
	content_type = clean_content_type(b.get("content_type"))
	if media.kind_of(content_type) not in ("image", "video"):
		raise ApiError(415, "unsupported_media", "Lens stores photos and videos", content_type=content_type)
	existing = frappe.db.get_value(
		"Lens Asset", {"owner_user": user, "sha256": b["sha256"]}, ["name", "source"]
	)
	if existing:
		if not existing[1]:
			frappe.db.set_value("Lens Asset", existing[0], "source", source, update_modified=False)
		return {"status": "duplicate", "asset": existing[0]}
	try:
		taken_hint = to_system(b["taken_hint"]) if b.get("taken_hint") else None
	except Exception:
		taken_hint = None
	extra = {
		"source": source,
		"favorite": bool(b.get("favorite")),
		"archived": bool(b.get("archived")),
		"hidden": bool(b.get("hidden")),
	}
	epoch = cint(accounts.get_account(user).session_epoch)
	result = engine.create_upload(
		user, None, epoch, "lens", b["filename"], b["size"], content_type, b["sha256"]
	)
	if result.get("deduplicated"):
		ref = frappe.db.get_value(
			"Cloudy Object Ref",
			result["ref"]["id"],
			["name", "blob", "size", "content_type", "filename"],
			as_dict=True,
		)
		asset_id, duplicate = lens.create_asset(user, ref, taken_hint, None, extra)
		return {"status": "duplicate" if duplicate else "done", "asset": asset_id}
	frappe.get_doc(
		{
			"doctype": "Lens Upload",
			"name": result["upload_id"],
			"user": user,
			"filename": b["filename"][:255],
			"taken_hint": taken_hint,
			**{k: int(v) if isinstance(v, bool) else v for k, v in extra.items()},
		}
	).insert(ignore_permissions=True)
	return {"status": "ticketed", "ticket": result["ticket"], "upload_id": result["upload_id"]}


def result(b: dict) -> dict:
	up = frappe.db.get_value(
		"Lens Upload",
		{"name": b["upload_id"], "user": b["user"]},
		["result_asset", "duplicate"],
		as_dict=True,
	)
	if not up:
		raise ApiError(404, "not_found", "Not found")
	return {"asset": up.result_asset, "duplicate": bool(up.duplicate)}


def _assets_by_source(user: str, sources: list[str]) -> dict[str, str]:
	if not sources:
		return {}
	rows = frappe.get_all(
		"Lens Asset",
		filters={"owner_user": user, "source": ["in", list(set(sources))]},
		fields=["name", "source"],
	)
	return {r.source: r.name for r in rows}


def link(b: dict) -> dict:
	"""Albums and Live Photo pairs, by source ids; items that were not imported are skipped."""
	user = _user(b["user"])
	albums = b.get("albums") or []
	live = b.get("live") or []
	wanted = [s for a in albums for s in a.get("assets") or []] + [
		s for p in live for s in (p["photo"], p["video"])
	]
	ids = _assets_by_source(user, [_source(s) for s in wanted])
	linked = 0
	for p in live:
		photo, video = ids.get(p["photo"]), ids.get(p["video"])
		if photo and video and photo != video:
			frappe.db.set_value("Lens Asset", photo, "live_video", video, update_modified=False)
			frappe.db.set_value("Lens Asset", video, "hidden", 1, update_modified=False)
			placement.relocate_assets([photo])
			linked += 1
	made = 0
	for a in albums:
		source = _source(a["source"])
		album = frappe.db.get_value("Lens Album", {"owner_user": user, "source": source}, "name")
		members = [ids[s] for s in a.get("assets") or [] if s in ids]
		members = [m for m in members if not frappe.db.get_value("Lens Asset", m, "hidden")]
		if not album:
			album = lens.create_album(user, a.get("title") or "Album", [])
			frappe.db.set_value("Lens Album", album, "source", source, update_modified=False)
			made += 1
		for i in range(0, len(members), 500):
			lens.add_to_album(album, user, members[i : i + 500])
		cover = ids.get(a.get("cover") or "")
		if cover and cover in members:
			lens.update_album(album, user, None, cover)
	return {"live_linked": linked, "albums_created": made, "albums": len(albums)}


def verify(b: dict) -> dict:
	"""Stored SHA-256 and processing state per source, for the tool's end-to-end comparison."""
	user = _user(b["user"])
	sources = [_source(s) for s in (b.get("sources") or [])[:MAX_BATCH]]
	if not sources:
		return {"items": {}}
	rows = frappe.db.sql(
		"""select a.source, a.name, a.size, a.media_state, bl.sha256 from `tabLens Asset` a
		join `tabCloudy Blob` bl on bl.name = a.`blob` where a.owner_user = %s and a.source in %s""",
		(user, tuple(sources)),
		as_dict=True,
	)
	return {
		"items": {
			r.source: {"asset": r.name, "sha256": r.sha256, "size": cint(r.size), "processing": r.media_state}
			for r in rows
		}
	}


# --- import jobs (admin screen <-> importer service) ------------------------------------------------------

SNAPSHOTS_KEY = "cloudy:lens:import-snapshots"
SNAPSHOT_TTL = 900  # seconds a snapshot stays listed after its importer last reported it
HEARTBEAT_SECONDS = 120  # a running job without a report for this long is handed out again
COUNTERS = (
	"total",
	"processed",
	"imported",
	"duplicate",
	"done_before",
	"skipped",
	"failed",
	"albums",
	"live_linked",
	"verified",
	"mismatched",
)


def snapshots(b: dict) -> dict:
	"""The importer reports the library snapshots it can read (prepared on the server). Reports are merged
	per snapshot, so a second importer (or a test run) does not hide another's; unseen ones age out."""
	now = time.time()
	known = {k: v for k, v in _snapshot_cache().items() if v.get("seen", 0) > now - SNAPSHOT_TTL}
	for snap in (b.get("snapshots") or [])[:50]:
		known[snap["id"]] = {
			**{
				k: snap.get(k)
				for k in (
					"id",
					"account_name",
					"account_email",
					"items",
					"bytes",
					"albums",
					"live",
					"created_at",
				)
			},
			"seen": now,
		}
	frappe.cache.set_value(SNAPSHOTS_KEY, known, expires_in_sec=SNAPSHOT_TTL)
	frappe.cache.set_value(SNAPSHOTS_KEY + ":seen", str(now_datetime()), expires_in_sec=SNAPSHOT_TTL)
	return {}


def _snapshot_cache() -> dict:
	cached = frappe.cache.get_value(SNAPSHOTS_KEY)
	return cached if isinstance(cached, dict) and "items" not in cached else {}


def _touch_snapshot(snapshot: str) -> None:
	"""A running job is a report too: its snapshot (and the importer) stay listed while it works."""
	known = _snapshot_cache()
	if snapshot in known:
		known[snapshot]["seen"] = time.time()
		frappe.cache.set_value(SNAPSHOTS_KEY, known, expires_in_sec=SNAPSHOT_TTL)
	frappe.cache.set_value(SNAPSHOTS_KEY + ":seen", str(now_datetime()), expires_in_sec=SNAPSHOT_TTL)


def _snapshot_list() -> list[dict]:
	now = time.time()
	items = [
		{k: v for k, v in x.items() if k != "seen"}
		for x in _snapshot_cache().values()
		if x.get("seen", 0) > now - SNAPSHOT_TTL
	]
	return sorted(items, key=lambda x: x.get("created_at") or "", reverse=True)


def claim(b: dict) -> dict:
	"""Hand the oldest queued job (or a running one whose importer went silent) to an importer that
	can read its snapshot."""
	ids = [str(x) for x in (b.get("snapshots") or [])[:50]]
	if not ids:
		return {"job": None}
	stale = add_to_date(now_datetime(), seconds=-HEARTBEAT_SECONDS)
	rows = frappe.db.sql(
		"""select name, target_user, snapshot from `tabLens Import`
		where snapshot in %(ids)s
		and (state = 'queued' or (state = 'running' and (heartbeat_at is null or heartbeat_at < %(stale)s)))
		order by creation limit 1 for update skip locked""",
		{"ids": tuple(ids), "stale": stale},
		as_dict=True,
	)
	if not rows:
		return {"job": None}
	job = rows[0]
	frappe.db.set_value(
		"Lens Import",
		job.name,
		{"state": "running", "started_at": now_datetime(), "heartbeat_at": now_datetime(), "control": None},
	)
	return {"job": {"id": job.name, "user": job.target_user, "snapshot": job.snapshot}}


def progress(b: dict) -> dict:
	"""Counters and new errors of a running job; answers what the administrator asked for."""
	job = b["job"]
	row = frappe.db.get_value("Lens Import", job, ["state", "control", "snapshot"], as_dict=True)
	if not row:
		return {"action": "cancel"}
	_touch_snapshot(row.snapshot)
	values = {k: cint((b.get("counters") or {}).get(k)) for k in COUNTERS if k in (b.get("counters") or {})}
	if "bytes" in (b.get("counters") or {}):
		values["bytes"] = float(b["counters"]["bytes"] or 0)
	values["heartbeat_at"] = now_datetime()
	if row.control == "pause":
		values["state"] = "paused"
	frappe.db.set_value("Lens Import", job, values, update_modified=False)
	have = frappe.db.count("Lens Import Error", {"lens_import": job})
	for e in (b.get("errors") or [])[: max(0, 500 - have)]:
		frappe.get_doc(
			{
				"doctype": "Lens Import Error",
				"lens_import": job,
				"source": str(e.get("source", ""))[:140],
				"error": str(e.get("error", ""))[:500],
			}
		).insert(ignore_permissions=True)
	return {"action": row.control or "continue"}


def finish(b: dict) -> dict:
	job = b["job"]
	state = b.get("state") if b.get("state") in ("completed", "failed", "cancelled", "paused") else "failed"
	values = {k: cint((b.get("counters") or {}).get(k)) for k in COUNTERS if k in (b.get("counters") or {})}
	if "bytes" in (b.get("counters") or {}):
		values["bytes"] = float(b["counters"]["bytes"] or 0)
	values.update(state=state, control=None, heartbeat_at=now_datetime(), last_error=(b.get("error") or None))
	if state != "paused":
		values["finished_at"] = now_datetime()
	frappe.db.set_value("Lens Import", job, values)
	from cloudy_core import audit

	audit.record(
		"lens.import_finished",
		subject=frappe.db.get_value("Lens Import", job, "target_user"),
		job=job,
		state=state,
	)
	if state in ("completed", "failed"):
		from cloudy_core.notifications import notify

		target, imported = frappe.db.get_value("Lens Import", job, ["target_user", "imported"])
		if state == "completed":
			notify(target, "lens.import.completed", {"count": int(imported or 0)}, "/lens")
		else:
			notify(target, "lens.import.failed", {"count": int(imported or 0)}, "/lens")
	return {}


# Administration


def _job_view(r) -> dict:
	return {
		"id": r.name,
		"user": r.target_user,
		"user_name": frappe.db.get_value("User", r.target_user, "full_name") or r.target_user,
		"snapshot": r.snapshot,
		"source": r.source_label,
		"state": r.state,
		"control": r.control or None,
		**{k: cint(r.get(k)) for k in COUNTERS},
		"bytes": float(r.bytes or 0),
		"created_at": r.creation,
		"started_at": r.started_at,
		"finished_at": r.finished_at,
		"heartbeat_at": r.heartbeat_at,
		"last_error": r.last_error,
	}


def admin_overview() -> dict:
	jobs = frappe.get_all("Lens Import", fields=["*"], order_by="creation desc", limit=50)
	return {
		"snapshots": _snapshot_list(),
		"importer_seen_at": frappe.cache.get_value(SNAPSHOTS_KEY + ":seen"),
		"jobs": [_job_view(j) for j in jobs],
	}


def admin_start(admin: str, snapshot: str, user: str) -> dict:
	_user(user)
	snap = next(
		(s for s in _snapshot_list() if s["id"] == snapshot),
		None,
	)
	if not snap:
		raise ApiError(404, "snapshot_not_found", "The importer does not report this snapshot")
	if frappe.db.exists(
		"Lens Import", {"target_user": user, "state": ["in", ("queued", "running", "paused")]}
	):
		raise ApiError(409, "import_in_progress", "An import into this library is already in progress")
	label = " · ".join(x for x in (snap.get("account_name"), snap.get("account_email")) if x)
	doc = frappe.get_doc(
		{
			"doctype": "Lens Import",
			"target_user": user,
			"snapshot": snapshot,
			"source_label": f"Immich: {label}"[:140],
			"state": "queued",
			"total": cint(snap.get("items")),
			"created_by_user": admin,
		}
	).insert(ignore_permissions=True)
	from cloudy_core import audit

	audit.record("lens.import_started", subject=user, job=doc.name)
	return _job_view(doc)


def admin_control(job: str, action: str) -> dict:
	r = frappe.db.get_value("Lens Import", job, "*", as_dict=True)
	if not r:
		raise ApiError(404, "not_found", "Not found")
	if action == "pause" and r.state in ("queued", "running"):
		frappe.db.set_value(
			"Lens Import", job, {"control": "pause", **({"state": "paused"} if r.state == "queued" else {})}
		)
	elif action == "resume" and r.state in ("paused", "failed", "cancelled"):
		frappe.db.set_value(
			"Lens Import", job, {"control": None, "state": "queued", "finished_at": None, "last_error": None}
		)
	elif action == "cancel" and r.state in ("queued", "running", "paused"):
		frappe.db.set_value(
			"Lens Import",
			job,
			{
				"control": "cancel",
				**({} if r.state == "running" else {"state": "cancelled", "finished_at": now_datetime()}),
			},
		)
	else:
		raise ApiError(409, "invalid_state", "Not possible in this state", state=r.state)
	return _job_view(frappe.db.get_value("Lens Import", job, "*", as_dict=True))


def admin_errors(job: str) -> list[dict]:
	return frappe.get_all(
		"Lens Import Error",
		filters={"lens_import": job},
		fields=["source", "error", "creation"],
		order_by="creation",
		limit=500,
	)
