"""Administration (admins only): media processing queue and retries, system overview, a user's devices,
transfers in progress and recent failures, and maintenance (garbage collection, stale uploads)."""

from __future__ import annotations

import json
import os
import platform
import time
from zoneinfo import ZoneInfo

import frappe
from frappe.utils import cint, flt, get_datetime, get_system_timezone

from cloudy_core import audit
from cloudy_core.api.router import ApiError, ApiRequest, ApiResponse, Route
from cloudy_core.api.schema import obj

TASK = {"type": "string", "enum": ["derive", "play"]}
UUIDS = {"type": "array", "items": {"type": "string", "format": "uuid"}, "maxItems": 500}


def media_queue(_request: ApiRequest):
	derive = dict(frappe.db.sql("select state, count(*) from `tabCloudy Media Item` group by state"))
	play = dict(
		frappe.db.sql(
			"select playback, count(*) from `tabCloudy Media Item` where kind = 'video' and playback is not null"
			" and playback != '' group by playback"
		)
	)
	motion = dict(
		frappe.db.sql(
			"select motion, count(*) from `tabCloudy Media Item` where kind = 'video' and motion is not null"
			" and motion != '' group by motion"
		)
	)
	meta = dict(
		frappe.db.sql(
			"select meta, count(*) from `tabCloudy Media Item` where kind in ('image', 'video') and meta is not null"
			" and meta != '' group by meta"
		)
	)
	tile = dict(
		frappe.db.sql(
			"select tile, count(*) from `tabCloudy Media Item` where kind in ('image', 'video') and tile is not null"
			" and tile != '' group by tile"
		)
	)
	failed = frappe.db.sql(
		"""select m.name as id, m.kind, m.content_type, b.size, m.error, m.attempts, m.play_attempts,
			case when m.state = 'failed' then 'derive' when m.playback = 'failed' then 'play' else 'motion' end as task,
			m.modified
		from `tabCloudy Media Item` m join `tabCloudy Blob` b on b.name = m.name
		where m.state = 'failed' or m.playback = 'failed' or m.motion = 'failed' order by m.modified desc limit 200""",
		as_dict=True,
	)
	last = frappe.db.sql("select max(processed_at) from `tabCloudy Media Item`")[0][0]
	from cloudy_core.storage import workers

	return {
		"derive": {k: cint(v) for k, v in derive.items()},
		"playback": {k: cint(v) for k, v in play.items()},
		"motion": {k: cint(v) for k, v in motion.items()},
		"meta": {k: cint(v) for k, v in meta.items()},
		"tile": {k: cint(v) for k, v in tile.items()},
		"workers": workers.listing(),
		"failed": [{**f, "size": cint(f.size)} for f in failed],
		"last_processed_at": last,
	}


def media_retry(request: ApiRequest):
	"""Queue failed jobs again with fresh attempts (all of them, or the ids given)."""
	ids = (request.body or {}).get("ids") or []
	cond, params = ("and name in %(ids)s", {"ids": tuple(ids)}) if ids else ("", {})
	count = cint(
		frappe.db.sql(
			f"select count(*) from `tabCloudy Media Item` where (state = 'failed' or playback = 'failed' or motion = 'failed') {cond}",
			params,
		)[0][0]
	)
	frappe.db.sql(
		f"""update `tabCloudy Media Item` set state = 'pending', attempts = 0, error = null, leased_until = null
		where state = 'failed' {cond}""",
		params,
	)
	frappe.db.sql(
		f"""update `tabCloudy Media Item` set playback = 'pending', play_attempts = 0, error = null,
		play_leased_until = null where playback = 'failed' {cond}""",
		params,
	)
	frappe.db.sql(
		f"""update `tabCloudy Media Item` set motion = 'pending', motion_attempts = 0, motion_leased_until = null
		where motion = 'failed' {cond}""",
		params,
	)
	frappe.db.sql(
		f"""update `tabCloudy Media Item` set meta = 'pending', meta_attempts = 0, meta_leased_until = null
		where meta = 'failed' {cond}""",
		params,
	)
	frappe.db.sql(
		f"""update `tabCloudy Media Item` set tile = 'pending', tile_attempts = 0, tile_leased_until = null
		where tile = 'failed' {cond}""",
		params,
	)
	audit.record("media.retried", count=count)
	return {"count": count}


def _meminfo() -> dict:
	info = {}
	try:
		with open("/proc/meminfo") as f:
			for line in f:
				key, value = line.split(":", 1)
				info[key] = int(value.split()[0]) * 1024
	except OSError:
		pass
	return {"total": info.get("MemTotal", 0), "available": info.get("MemAvailable", 0)}


def system(_request: ApiRequest):
	"""Versions, host resources, database and queue sizes, integrity and backup state."""
	from frappe.utils.background_jobs import get_queue

	from cloudy_core.storage import volume_state

	try:
		load = [round(x, 2) for x in os.getloadavg()]
	except OSError:
		load = []
	db_bytes = frappe.db.sql(
		"select coalesce(sum(data_length + index_length), 0) from information_schema.tables where table_schema = database()"
	)[0][0]
	queues = {}
	for name in ("short", "default", "long"):
		try:
			queues[name] = get_queue(name).count
		except Exception:
			queues[name] = None
	scrub = frappe.db.get_global("cloudy_last_scrub")
	root = os.statvfs("/")
	return {
		"versions": {
			"cloudy": frappe.get_attr("cloudy_core.__version__"),
			"frappe": frappe.__version__,
			"python": platform.python_version(),
		},
		"host": {
			"cpus": os.cpu_count(),
			"load": load,
			"memory": _meminfo(),
			# The container's root filesystem lives on the host's internal disk (Docker storage).
			"internal_disk": {"total": root.f_blocks * root.f_frsize, "free": root.f_bavail * root.f_frsize},
			"time": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
		},
		"storage": volume_state(),
		"database_bytes": cint(db_bytes),
		"queues": queues,
		"integrity": json.loads(scrub) if scrub else None,
		# No independent backup disk is attached yet (hardware gate): say so instead of implying a backup.
		"backup": {
			"configured": bool(frappe.conf.get("cloudy_backup_repository")),
			"independent": False,
			"note": "independent_disk_missing",
		},
		"media": {
			"pending": cint(
				frappe.db.sql(
					"select count(*) from `tabCloudy Media Item` where state in ('pending', 'processing')"
					" or playback in ('pending', 'processing')"
				)[0][0]
			),
		},
		"transfer": {
			"active_uploads": frappe.db.count(
				"Cloudy Upload Session", {"state": ["in", ("open", "ticketed")]}
			),
			"bytes_last_day": flt(
				frappe.db.sql(
					"select coalesce(sum(size), 0) from `tabCloudy Blob` where creation > now() - interval 1 day"
				)[0][0]
			),
		},
	}


def _uptime_seconds() -> int | None:
	try:
		with open("/proc/uptime") as f:
			return int(float(f.read().split()[0]))
	except OSError, ValueError, IndexError:
		return None


OVERVIEW_DAYS = 14


def overview(_request: ApiRequest):
	"""The administration home (design 80): what each app holds and gained this week, items added per day
	over two weeks, and the state of the services Cloudy relies on. Every figure is measured, none estimated."""
	from frappe.utils import add_days, getdate

	from cloudy_core.storage import volume_state, workers

	start = add_days(getdate(), -(OVERVIEW_DAYS - 1))
	apps, daily = [], {}
	for path in frappe.get_hooks("cloudy_admin_summary"):
		summary = frappe.get_attr(path)(start)
		apps.append({"id": summary["id"], "total": cint(summary["total"]), "week": cint(summary["week"])})
		for day, count in summary["daily"].items():
			daily[str(day)] = daily.get(str(day), 0) + cint(count)
	days = [str(add_days(start, i)) for i in range(OVERVIEW_DAYS)]
	seen = {w["family"] for w in workers.listing() if w.get("status") != "outdated"}
	media = frappe.db.sql(
		"""select coalesce(sum(state in ('pending', 'processing') or playback in ('pending', 'processing')), 0),
			coalesce(sum(state = 'failed' or playback = 'failed' or motion = 'failed'), 0)
		from `tabCloudy Media Item`"""
	)[0]
	db_bytes = frappe.db.sql(
		"select coalesce(sum(data_length + index_length), 0) from information_schema.tables where table_schema = database()"
	)[0][0]
	return {
		"uptime_seconds": _uptime_seconds(),
		"apps": apps,
		"uploads": [{"date": d, "count": daily.get(d, 0)} for d in days],
		"services": {
			"database": {"ok": frappe.db.sql("select 1")[0][0] == 1, "bytes": cint(db_bytes)},
			"media": {"ok": "media" in seen},
			"intelligence": {f: f in seen for f in ("faces", "clip", "ocr")},
			"storage": volume_state(),
			"queue": {"pending": cint(media[0]), "failed": cint(media[1])},
		},
	}


# --- devices and sessions of one account -------------------------------------------------------------


def _account_user(request: ApiRequest, modify: bool = False) -> str:
	from cloudy_core.api.admin import _modifiable
	from cloudy_core.identity import accounts

	return _modifiable(request) if modify else accounts.user_of_account(request.params["account_id"])


def user_devices(request: ApiRequest):
	from cloudy_core.identity import devices, sessions

	user = _account_user(request)
	active = sessions.active_hashes(user)
	current = frappe.session.data.get("cloudy_device")
	return {"devices": [devices.view(row, current, active) for row in devices.list_for(user)]}


def revoke_user_device(request: ApiRequest):
	"""Sign one device out: its session ends, its uploads stop and its links stop working."""
	from cloudy_core.identity import devices

	user = _account_user(request, modify=True)
	doc = devices.get_owned(user, request.params["device_id"])
	if doc is None:
		raise ApiError(404, "not_found", "Not found")
	if doc.name == frappe.session.data.get("cloudy_device"):
		raise ApiError(409, "current_device", "Sign this device out from your own account page")
	if devices.revoke(doc, reason="revoked_by_admin"):
		audit.record("device.revoked_by_admin", subject=user, device=doc.name)
	return ApiResponse(None, 204)


# --- transfers ----------------------------------------------------------------------------------------

# File names are left out on purpose: administration sees who, how much and why, not what.
_UPLOAD_COLS = """u.name as id, u.user, coalesce(nullif(us.full_name, ''), u.user) as user_name, u.app,
	u.content_type, u.size, u.state, u.opened_at, u.last_activity_at, u.ticket_expires_at, u.creation"""


def transfers(_request: ApiRequest):
	active = frappe.db.sql(
		f"""select {_UPLOAD_COLS} from `tabCloudy Upload Session` u left join `tabUser` us on us.name = u.user
		where u.state in ('ticketed', 'open') order by u.creation desc limit 200""",
		as_dict=True,
	)
	failures = frappe.db.sql(
		f"""select {_UPLOAD_COLS}, u.failure_reason, u.modified from `tabCloudy Upload Session` u
		left join `tabUser` us on us.name = u.user
		where u.state in ('failed', 'expired', 'cancelled') and u.modified > now() - interval 7 day
		order by u.modified desc limit 100""",
		as_dict=True,
	)
	day = frappe.db.sql(
		"""select state, count(*), coalesce(sum(size), 0) from `tabCloudy Upload Session`
		where creation > now() - interval 1 day group by state"""
	)
	return {
		"active": [{**r, "size": cint(r.size)} for r in active],
		"recent_failures": [{**r, "size": cint(r.size)} for r in failures],
		"last_day": {state: {"count": cint(n), "bytes": cint(b)} for state, n, b in day},
	}


def cancel_transfer(request: ApiRequest):
	from cloudy_core.storage import engine

	upload_id = request.params["upload_id"]
	state = frappe.db.get_value("Cloudy Upload Session", upload_id, "state")
	if state is None:
		raise ApiError(404, "not_found", "Not found")
	if state not in engine.ACTIVE_SESSION_STATES:
		raise ApiError(409, "upload_not_active", "This upload is no longer in progress", state=state)
	engine.fail_upload(upload_id, "cancelled_by_admin", state="cancelled")
	audit.record("storage.upload_cancelled_by_admin", subject=upload_id)
	return ApiResponse(None, 204)


# --- maintenance --------------------------------------------------------------------------------------


def maintenance(_request: ApiRequest):
	from frappe.utils.scheduler import is_scheduler_disabled

	from cloudy_core.settings import get_settings
	from cloudy_core.storage import engine, holds

	until = frappe.cache.get_value(engine.GC_PAUSE_KEY)
	until = float(until) if until and float(until) > time.time() else None
	active = holds.active()
	if active:  # naive system-time values; the latest expiry is when the collector runs again
		latest = get_datetime(active[0].expires_at).replace(tzinfo=ZoneInfo(get_system_timezone()))
		until = max(until or 0, latest.timestamp())
	blobs = dict(frappe.db.sql("select state, count(*) from `tabCloudy Blob` group by state"))
	idle_hours = cint(get_settings().upload_idle_hours)
	stale = frappe.db.sql(
		"""select count(*) from `tabCloudy Upload Session` where (state = 'ticketed' and ticket_expires_at < now())
		or (state = 'open' and last_activity_at < now() - interval %s hour)""",
		idle_hours,
	)[0][0]
	return {
		"gc": {
			"paused_until": time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(until)) if until else None,
			"held": engine.gc_held(),
			"holds": holds.describe(),
			"candidates": cint(blobs.get("gc_candidate")),
			"quarantined": cint(blobs.get("quarantined")),
			"releasing": cint(blobs.get("releasing")),
			"release_failed": cint(
				frappe.db.sql(
					"select count(*) from `tabCloudy Blob` where state = 'releasing' and release_attempts > 0"
				)[0][0]
			),
		},
		"uploads": {"stale": cint(stale), "idle_hours": idle_hours},
		"scheduler_enabled": not is_scheduler_disabled(),
	}


def maintenance_gc(request: ApiRequest):
	from cloudy_core.storage import engine

	b = request.body or {}
	if b.get("action") == "pause":
		minutes = cint(b.get("minutes") or 60)
		engine.pause_gc(minutes * 60)
		audit.record("storage.gc_paused", minutes=minutes)
	else:
		engine.resume_gc()
		audit.record("storage.gc_resumed")
	return maintenance(request)


def maintenance_expire_uploads(_request: ApiRequest):
	from cloudy_core.storage import engine

	return {"expired": engine.expire_uploads()}


ROUTES = (
	Route("GET", "admin/media", media_queue, access="admin", summary="Media processing queue and failures"),
	Route(
		"POST",
		"admin/media/retry",
		media_retry,
		access="admin",
		body=obj({"ids": UUIDS}),
		summary="Retry failed media jobs (all, or the given items)",
	),
	Route(
		"GET",
		"admin/overview",
		overview,
		access="admin",
		summary="Administration home: content, activity, services",
	),
	Route(
		"GET", "admin/system", system, access="admin", summary="Server, resources, integrity and backup state"
	),
	Route(
		"GET",
		"admin/users/{account_id}/devices",
		user_devices,
		access="admin",
		summary="An account's devices",
	),
	Route(
		"POST",
		"admin/users/{account_id}/devices/{device_id}/revoke",
		revoke_user_device,
		access="admin",
		summary="Sign one of an account's devices out",
	),
	Route(
		"GET", "admin/transfers", transfers, access="admin", summary="Uploads in progress and recent failures"
	),
	Route(
		"POST",
		"admin/transfers/{upload_id}/cancel",
		cancel_transfer,
		access="admin",
		summary="Cancel an upload",
	),
	Route(
		"GET",
		"admin/maintenance",
		maintenance,
		access="admin",
		summary="Garbage collection and stale uploads",
	),
	Route(
		"POST",
		"admin/maintenance/gc",
		maintenance_gc,
		access="admin",
		body=obj(
			{
				"action": {"type": "string", "enum": ["pause", "resume"]},
				"minutes": {"type": "integer", "minimum": 5, "maximum": 1440},
			},
			("action",),
		),
		summary="Pause or resume garbage collection",
	),
	Route(
		"POST",
		"admin/maintenance/expire-uploads",
		maintenance_expire_uploads,
		access="admin",
		summary="Expire stale uploads now",
	),
)
