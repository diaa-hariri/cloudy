"""Storage engine decisions, all made in MariaDB transactions with explicit row locks.

Lock order, everywhere: Cloudy Account (the owner) -> Cloudy Storage Volume -> Cloudy Upload Session
-> Cloudy Blob. Taking locks in one order makes deadlocks impossible between these code paths.

Invariants (Revision 1, 03 §10 and 04 §1):
- usage + active reservations never exceed the quota; volume free space minus active reservations
  never drops below the floor;
- a Blob with at least one Cloudy Object Ref is never quarantined or deleted (I-REF); reference
  creation and garbage collection both lock the Blob row and recount references under the lock;
- a Blob its owner deleted for good (`releasing`, D-150) no longer counts towards usage and never gets
  a reference again: deduplication, recovery and copies only use live Blobs;
- only a committed Blob with a reference is ever served (I-FIN-1);
- deduplication happens only within one owner, never across accounts.

Every read that decides one of these (sums, counts, existence) is a locking read: under REPEATABLE
READ a plain SELECT would use the snapshot taken before the row lock was granted and miss rows that
the transaction we waited for has just committed (found by the concurrent-quota test). MariaDB 11.8
(innodb_snapshot_isolation) reports such a conflict as error 1020 instead, so every decision runs in
a fresh transaction and is retried on 1020, deadlock or lock-wait timeout (`transactional`).
"""

from __future__ import annotations

import hashlib
import hmac
import time
import uuid
from datetime import timedelta

import frappe
from frappe.utils import add_to_date, cint, get_datetime, now_datetime

from cloudy_core import audit
from cloudy_core.api.router import ApiError
from cloudy_core.settings import get_settings
from cloudy_core.storage import VOLUME, layout, relocate, volume_state
from cloudy_core.timeutil import to_system

GB = 1_000_000_000
RETRY_ERRORS = (1020, 1205, 1213)  # record changed since read, lock wait timeout, deadlock
ATTEMPTS = 5


def transactional(fn):
	"""Run a storage decision in its own transaction, retrying on concurrency conflicts.

	Work done earlier in the request is committed first, so the decision's first statement takes its
	locks with no older snapshot. Audit events queued by a failed attempt are discarded."""
	import functools
	import random

	@functools.wraps(fn)
	def run(*args, **kwargs):
		frappe.db.commit()
		for attempt in range(ATTEMPTS):
			queue = getattr(frappe.local, "cloudy_audit_queue", None)
			queued = len(queue) if queue is not None else 0
			try:
				return fn(*args, **kwargs)
			except Exception as e:
				code = getattr(getattr(e, "__cause__", None) or e, "args", (None,))[0]
				if code not in RETRY_ERRORS or attempt == ATTEMPTS - 1:
					raise
				frappe.db.rollback()
				if queue is not None:
					del queue[queued:]
				time.sleep(random.uniform(0.01, 0.05) * (attempt + 1))
		raise AssertionError("unreachable")

	return run


ACTIVE_SESSION_STATES = ("ticketed", "open")
LIVE_BLOB_STATES = ("committed", "gc_candidate")
APPS = ("lens", "drive")
# Apps whose files belong to one of their items (Flow: a task's conversation). Even the person who sent such a file
# only reaches it through the app, which checks the item: never through the general reference routes (D-208).
SCOPED_APPS = ("flow",)


# --- locking helpers ----------------------------------------------------------------------------------


def _lock(doctype: str, name: str, fields: str = "name") -> dict | None:
	# Column names are quoted: `blob` is a reserved word in MariaDB.
	columns = ", ".join(f"`{f.strip()}`" for f in fields.split(","))
	rows = frappe.db.sql(
		f"select {columns} from `tab{doctype}` where name = %s for update", name, as_dict=True
	)
	return rows[0] if rows else None


ACCOUNT_FIELDS = "name, user, quota_bytes, used_bytes, session_epoch"


def _lock_account(user: str) -> dict:
	from cloudy_core.identity.accounts import get_account

	account = get_account(user)  # created on first use (outside the lock is fine: unique on user)
	return _lock("Cloudy Account", account.name, ACCOUNT_FIELDS)


def _lock_owner(user: str | None) -> dict | None:
	"""Lock a Blob owner's account for the collector, keeping the lock order (account, then Blob).

	Unlike _lock_account it never creates an account for a user that no longer exists: an erased
	account's files (account_deletion.purge deletes the User and its account after dropping the
	references) are still collected, with no usage left to adjust. Creating one failed the Link
	validation and stopped every GC pass (storage review of 2026-12-12)."""
	name = frappe.db.get_value("Cloudy Account", {"user": user}) if user else None
	if name:
		return _lock("Cloudy Account", name, ACCOUNT_FIELDS)
	if user and frappe.db.exists("User", user):
		return _lock_account(user)
	return None


def _isolated(step):
	"""Run one collector item in a savepoint: (result, None), or (None, (error, traceback)).

	A concurrency conflict still retries the whole transaction (`transactional`). Any other failure
	undoes this item only, with the audit events it queued, so one bad record cannot block the
	others."""
	queue = getattr(frappe.local, "cloudy_audit_queue", None)
	queued = len(queue) if queue is not None else 0
	frappe.db.savepoint("cloudy_gc_item")
	try:
		return step(), None
	except Exception as e:
		code = getattr(getattr(e, "__cause__", None) or e, "args", (None,))[0]
		if code in RETRY_ERRORS:
			raise
		trace = frappe.get_traceback()
		frappe.db.rollback(save_point="cloudy_gc_item")
		if queue is not None:
			del queue[queued:]
		return None, (e, trace)


def _item_failed(stage: str, name: str, failure) -> None:
	"""Record a collector item that failed and move it behind the others. A candidate waits a new
	grace period; a released file counts one more attempt (claims are ordered by attempts)."""
	error, trace = failure
	message = f"{type(error).__name__}: {error}"[:500]
	if stage == "candidate":
		frappe.db.sql(
			"update `tabCloudy Blob` set gc_marked_at = %s where name = %s and state = 'gc_candidate'",
			(now_datetime(), name),
		)
	else:
		frappe.db.sql(
			"""update `tabCloudy Blob` set release_attempts = release_attempts + 1, release_error = %s
			where name = %s and state = 'releasing'""",
			(message, name),
		)
	frappe.log_error(
		title="Cloudy GC item failed", message=trace, reference_doctype="Cloudy Blob", reference_name=name
	)
	audit.record(
		"storage.gc_item_failed", outcome="failure", subject=name, stage=stage, error=type(error).__name__
	)


def quota_for(account: dict) -> int:
	if cint(account.get("quota_bytes")) > 0:
		return cint(account["quota_bytes"])
	return cint(get_settings().storage_default_quota_gb) * GB  # 0: no quota (volume bound)


def _active_reserved(field: str, value: str, lock: bool = False) -> int:
	return cint(
		frappe.db.sql(
			f"select coalesce(sum(bytes), 0) from `tabCloudy Storage Reservation` where {field} = %s and state = 'active'"
			+ (" for update" if lock else ""),
			value,
		)[0][0]
	)


def usage(user: str) -> dict:
	"""Storage the account uses: stored bytes (each stored file counted once, as the quota counts it)
	and the share of each app. A file used by Lens counts for Lens, otherwise for Drive; bytes no
	reference uses any more (waiting for garbage collection) count as `other`."""
	from cloudy_core.identity.accounts import get_account

	account = get_account(user)
	quota = quota_for(account.as_dict())
	return {
		"quota_bytes": quota or None,
		"used_bytes": cint(account.used_bytes),
		"reserved_bytes": _active_reserved("user", user),
		"by_app": cached_usage_by_app(user),
		"cleanup": pending_cleanup(user),
	}


def summary(user: str, usage_now: dict, admin: bool) -> dict:
	"""Storage summary v2 (feature `storage_summary_v2`): one consistent answer for the web and the apps.

	- `account`: what the account stores (`used_bytes`, each stored file once, as the quota counts it), what its
	  items add up to before deduplication (`logical_bytes`) and the difference (`saved_bytes`), the quota, and
	  `available_bytes`: what the account can still add, the smaller of what its quota leaves and what the
	  server can still accept (free space above Cloudy's reserve floor, less uploads in progress). `limited_by`
	  says which of the two applies. The server's own figures are not part of it.
	- `server` (administrators only): each storage volume as the filesystem reports it (capacity, in use,
	  reserved for the system, available), Cloudy's reserve floor, the originals Cloudy stores on it, and the
	  rest (previews, backups kept on the same disk, other files). Backup disks are never counted as space for
	  Cloudy's files."""
	by_app = usage_now["by_app"]
	used = cint(usage_now["used_bytes"])
	reserved = cint(usage_now["reserved_bytes"])
	quota = cint(usage_now["quota_bytes"])
	v = volume_state()
	server_room = 0
	if v["writable"]:
		server_room = max(
			0, cint(v.get("free_bytes")) - cint(v.get("floor_bytes")) - _active_reserved("volume", VOLUME)
		)
	quota_room = max(0, quota - used - reserved) if quota else None
	limited_by = "quota" if quota_room is not None and quota_room <= server_room else "server"
	available = quota_room if limited_by == "quota" else server_room
	unavailable = bool(by_app.get("unavailable"))
	logical = by_app.get("logical") or {}
	logical_total = sum(logical.values()) + cint(by_app.get("other"))
	account = {
		"used_bytes": used,
		"reserved_bytes": reserved,
		"quota_bytes": quota or None,
		"available_bytes": available,
		"limited_by": limited_by,
		"storage_writable": bool(v["writable"]),
		"logical_bytes": None if unavailable else max(logical_total, used),
		"saved_bytes": None if unavailable else max(0, logical_total - used),
		"apps": {
			app: {
				"stored_bytes": cint(by_app.get(app)),
				"logical_bytes": None if unavailable else cint(logical.get(app)),
				"trash_bytes": cint((by_app.get("trash") or {}).get(app)),
			}
			for app in (*APPS, *SCOPED_APPS)
		},
		"other_bytes": cint(by_app.get("other")),
		"split_available": not unavailable,
	}
	out = {"version": 2, "account": account}
	if admin:
		out["server"] = server_storage()
	return out


def server_storage() -> dict:
	"""Server-wide storage for administrators: volumes as the filesystem reports them and Cloudy's share."""
	v = volume_state()
	originals = cint(
		frappe.db.sql(
			"""select coalesce(sum(size), 0) from `tabCloudy Blob`
			where state in ('committed', 'gc_candidate', 'pending', 'releasing', 'quarantining')"""
		)[0][0]
	)
	total, used, fs_reserved = (
		cint(v.get("total_bytes")),
		cint(v.get("used_bytes")),
		cint(v.get("fs_reserved_bytes")),
	)
	reported = bool(v["ready"]) and total > 0 and used > 0
	volume = {
		"id": VOLUME,
		"role": "primary",
		"ready": bool(v["ready"]),
		"writable": bool(v["writable"]),
		"total_bytes": total or None,
		"used_bytes": used if reported else None,
		"fs_reserved_bytes": fs_reserved if reported else None,
		"available_bytes": cint(v.get("free_bytes")) if v["ready"] else None,
		"floor_bytes": cint(v.get("floor_bytes")),
		"uploads_reserved_bytes": _active_reserved("volume", VOLUME),
		"originals_bytes": originals,
		# Everything else on the volume: previews and playback copies, backups kept on the same disk, the
		# filesystem's own metadata and any other files.
		"other_bytes": max(0, used - originals) if reported else None,
	}
	return {"volumes": [volume], "backup_disk": {"configured": False, "counted_as_space": False}}


def pending_cleanup(user: str) -> dict:
	"""Files waiting for garbage collection.

	- `bytes`, `files`, `freed_by`: stored files no reference uses any more for another reason than a
	  permanent deletion (account deletion, interrupted operations). They still count towards usage
	  until the collector takes them, `gc_grace_hours` after their last reference went.
	- `releasing_*`: files the user deleted for good (D-150). They no longer count; the collector
	  deletes their bytes within a minute. `failed_files` had a failed deletion (retried every pass),
	  `error` is the last failure."""
	from cloudy_core.timeutil import to_iso

	size, count, last = frappe.db.sql(
		"""select coalesce(sum(size), 0), count(*), max(gc_marked_at) from `tabCloudy Blob`
		where user = %s and state = 'gc_candidate'""",
		user,
	)[0]
	due = add_to_date(last, hours=cint(get_settings().gc_grace_hours)) if last else None
	r_size, r_count, failed, error = frappe.db.sql(
		"""select coalesce(sum(size), 0), count(*), coalesce(sum(release_attempts > 0), 0),
			max(case when release_attempts > 0 then release_error end)
		from `tabCloudy Blob` where user = %s and state = 'releasing'""",
		user,
	)[0]
	return {
		"bytes": cint(size),
		"files": cint(count),
		"freed_by": to_iso(get_datetime(due)) if due else None,
		"releasing_bytes": cint(r_size),
		"releasing_files": cint(r_count),
		"failed_files": cint(failed),
		"error": error or None,
	}


USAGE_CACHE_SECONDS = 60
USAGE_STATEMENT_SECONDS = 20


def _usage_key(user: str) -> str:
	return f"cloudy:usage-by-app:{user}"


def usage_changed(user: str) -> None:
	"""The account's stored files or their place changed (a reference added or removed, a file released,
	an app's trash moved): its next storage answer computes the split again. Dropped now and once more
	after the commit, so a request that read the old rows meanwhile cannot keep them cached. Changes made
	by the collector in the background show within USAGE_CACHE_SECONDS."""
	key = _usage_key(user)
	frappe.cache.delete_value(key)
	frappe.db.after_commit.add(lambda: frappe.cache.delete_value(key))


def unavailable_usage_by_app() -> dict:
	"""The split's shape with no figures, marked `unavailable`: clients that require the object (the iPhone
	app of build 92 cannot decode a storage answer without it) still load; they show no split."""
	return {
		"lens": 0,
		"drive": 0,
		"flow": 0,
		"other": 0,
		"trash": {"lens": 0, "drive": 0},
		"kinds": {"lens": {"photos": 0, "videos": 0}, "drive": {"documents": 0, "media": 0}},
		"unavailable": True,
	}


def cached_usage_by_app(user: str) -> dict:
	"""usage_by_app, computed at most once a minute per account and never twice at the same time (D-166):
	pages ask for it on every navigation and tab switch, on several devices. While one request computes it,
	the others answer with the last result (or wait a few seconds for the first one). `used_bytes` and the
	quota stay live; only this split can be up to a minute old. The split never fails the storage answer:
	without a result in time it is the last one computed (kept a day), else `unavailable_usage_by_app`."""
	key = _usage_key(user)
	cached = frappe.cache.get_value(key)
	if cached and time.time() - cached["at"] < USAGE_CACHE_SECONDS:
		return cached["value"]
	stale = cached["value"] if cached else unavailable_usage_by_app()
	lock = frappe.cache.make_key(f"cloudy:usage-by-app-lock:{user}")
	if not frappe.cache.set(lock, 1, nx=True, ex=USAGE_STATEMENT_SECONDS + 5):
		if cached:
			return stale
		for _ in range(20):  # the first computation for this account is under way
			time.sleep(0.25)
			if fresh := frappe.cache.get_value(key):
				return fresh["value"]
		return stale
	try:
		value = usage_by_app(user)
	except Exception:
		frappe.log_error(title="Cloudy storage split failed")
		return stale
	finally:
		frappe.cache.delete(lock)
	frappe.cache.set_value(key, {"at": time.time(), "value": value}, expires_in_sec=86400)
	return value


def usage_by_app(user: str) -> dict:
	"""The account's stored bytes split by app, from the same rows `used_bytes` counts (each stored
	file once). A file belongs to the app that uses it outside the trash (Lens first), otherwise to
	the app whose trash holds it: `trash` is what emptying each app's trash would free. Apps say which
	of their references are in their trash through the `cloudy_trashed_refs` hook (an SQL query of
	reference names with a `%(user)s` parameter). `kinds` splits what is outside the trash by type.
	`other`: files no reference uses any more, waiting for garbage collection."""
	trashed = [frappe.get_attr(h)() for h in frappe.get_hooks("cloudy_trashed_refs")]
	trash_join = (
		"left join (" + " union ".join(f"({q})" for q in trashed) + ") t on t.ref = r.name"
		if trashed
		else "left join (select null as ref) t on 1 = 0"
	)
	# Bounded on the server: a statement over the limit is stopped by MariaDB (the caller keeps its
	# last result) instead of running on after the client has gone.
	rows = frappe.db.sql(
		f"""set statement max_statement_time = {USAGE_STATEMENT_SECONDS} for
		select x.owner_app, x.kind, coalesce(sum(x.size), 0) from (
			select b.size,
				case
					when max(r.app = 'lens' and t.ref is null) then 'lens'
					when max(r.app = 'drive' and t.ref is null) then 'drive'
					when max(r.app = 'flow') then 'flow'
					when max(r.app = 'lens') then 'lens_trash'
					when max(r.app = 'drive') then 'drive_trash'
					else 'other'
				end as owner_app,
				case
					when max(r.content_type like 'video/%%') then 'video'
					when max(r.content_type like 'image/%%') then 'image'
					when max(r.content_type like 'audio/%%') then 'audio'
					else 'document'
				end as kind
			from `tabCloudy Blob` b
			left join `tabCloudy Object Ref` r on r.`blob` = b.name
			{trash_join}
			where b.user = %(user)s and b.state in ('committed', 'gc_candidate')
			group by b.name, b.size
		) x group by x.owner_app, x.kind""",
		{"user": user},
	)
	total = {"lens": 0, "drive": 0, "flow": 0, "lens_trash": 0, "drive_trash": 0, "other": 0}
	kinds = {"lens": {"photos": 0, "videos": 0}, "drive": {"documents": 0, "media": 0}}
	for owner_app, kind, size in rows:
		size = cint(size)
		total[owner_app] += size
		if owner_app == "lens":
			kinds["lens"]["videos" if kind == "video" else "photos"] += size
		elif owner_app == "drive":
			kinds["drive"]["documents" if kind == "document" else "media"] += size
	logical = {}
	for hook in frappe.get_hooks("cloudy_logical_usage"):
		app, query = frappe.get_attr(hook)()
		logical[app] = cint(
			frappe.db.sql(
				f"set statement max_statement_time = {USAGE_STATEMENT_SECONDS} for {query}", {"user": user}
			)[0][0]
		)
	return {
		# Each app's share includes its trash (trash counts until it is emptied or expires).
		"lens": total["lens"] + total["lens_trash"],
		"drive": total["drive"] + total["drive_trash"],
		"flow": total["flow"],
		"other": total["other"],
		"trash": {"lens": total["lens_trash"], "drive": total["drive_trash"]},
		"kinds": kinds,
		# What each app's items add up to before deduplication (Drive: every version), for the summary.
		"logical": logical,
	}


@transactional
def recount_usage(user: str, reason: str = "check") -> dict:
	"""Set the account's used bytes from the stored files it owns (live states: committed and waiting
	for GC, exactly what commit adds and quarantine removes). Repairs drift, e.g. an account recreated
	for an address whose files were still stored (incident of 2026-12-07)."""
	return _recount_usage(user, reason)


def _recount_usage(user: str, reason: str) -> dict:
	"""recount_usage inside the caller's transaction (account provisioning)."""
	usage_changed(user)
	account = _lock_account(user)
	actual = cint(
		frappe.db.sql(
			"""select coalesce(sum(size), 0) from `tabCloudy Blob`
			where user = %s and state in ('committed', 'gc_candidate') for update""",
			user,
		)[0][0]
	)
	before = cint(account["used_bytes"])
	if actual != before:
		frappe.db.set_value("Cloudy Account", account["name"], "used_bytes", actual, update_modified=False)
		audit.record("storage.usage_reconciled", subject=user, before=before, after=actual, reason=reason)
	return {"user": user, "before": before, "after": actual}


def recount_all_usage() -> None:
	"""Scheduled (daily): every account's used bytes match its stored files."""
	for user in frappe.get_all("Cloudy Account", pluck="user"):
		try:
			recount_usage(user)
			audit.flush()
			frappe.db.commit()
		except Exception:
			frappe.db.rollback()
			frappe.log_error(title="Cloudy storage usage recount failed")


# --- validity of an upload (re-checked on every transfer request and at commit) ----------------------


def upload_problem(session: dict) -> str | None:
	"""Why an upload may not continue, or None. Live checks: device, account, epoch, app access."""
	if session["state"] not in ACTIVE_SESSION_STATES:
		return "upload_" + ("revoked" if session["state"] == "revoked" else "closed")
	row = frappe.db.sql(
		"""select u.enabled, a.session_epoch, d.status as device_status, d.user as device_user
		from `tabUser` u
		join `tabCloudy Account` a on a.user = u.name
		left join `tabCloudy Device` d on d.name = %(device)s
		where u.name = %(user)s""",
		{"user": session["user"], "device": session.get("device")},
		as_dict=True,
	)
	if not row or not row[0].enabled:
		return "upload_revoked"
	r = row[0]
	if session.get("device") and (r.device_status != "active" or r.device_user != session["user"]):
		return "upload_revoked"
	if cint(r.session_epoch) != cint(session.get("epoch")):
		return "upload_revoked"
	if session["app"] == "scan":
		# Smart Scan's temporary files (D-192): allowed while the person can use Agenda, Tempo or Drive.
		from cloudy_core.docintel import service

		return None if service.destinations(session["user"]) else "upload_revoked"
	from cloudy_core.apps import app_role

	if app_role(session["app"]) not in frappe.get_roles(session["user"]):
		return "upload_revoked"
	return None


def _release(reservation: str | None, reason: str) -> None:
	if reservation:
		frappe.db.sql(
			"""update `tabCloudy Storage Reservation` set state = 'released', released_reason = %s, modified = %s
			where name = %s and state = 'active'""",
			(reason[:80], now_datetime(), reservation),
		)


def _close_session(session: dict, state: str, reason: str) -> None:
	frappe.db.set_value(
		"Cloudy Upload Session",
		session["name"],
		{"state": state, "failure_reason": reason[:80]},
		update_modified=True,
	)
	_release(session.get("reservation"), reason)
	if session.get("blob"):
		frappe.db.sql(
			"update `tabCloudy Blob` set state = 'failed', modified = %s where name = %s and state = 'pending' and upload = %s",
			(now_datetime(), session["blob"], session["name"]),
		)


def _refuse(status: int, code: str, title: str):
	"""Commit the state change that led to a refusal (closing a revoked or expired upload, releasing
	its reservation, its audit event), then refuse: the router rolls back on errors."""
	from cloudy_core import audit as _audit

	_audit.flush()
	frappe.db.commit()
	raise ApiError(status, code, title)


# Upload sessions counted against the parallel-uploads cap (N-035).
LIVE_TICKET_MINUTES = 2
LIVE_UPLOAD_MINUTES = 5
SESSION_FIELDS = "name, user, device, epoch, app, filename, content_type, size, sha256, state, reservation, ticket_expires_at, last_activity_at, blob, ref"


def _lock_session(upload_id: str) -> dict:
	session = _lock("Cloudy Upload Session", upload_id, SESSION_FIELDS)
	if not session:
		raise ApiError(404, "upload_not_found", "Upload not found")
	return session


def revoke_uploads(user: str, device: str | None = None, reason: str = "revoked") -> int:
	"""Revoke a user's (or one device's) active uploads and release their reservations at once."""
	filters = {"user": user, "state": ["in", ACTIVE_SESSION_STATES]}
	if device:
		filters["device"] = device
	count = 0
	for name in frappe.get_all("Cloudy Upload Session", filters=filters, pluck="name"):
		session = _lock("Cloudy Upload Session", name, SESSION_FIELDS)
		if session and session["state"] in ACTIVE_SESSION_STATES:
			_close_session(session, "revoked", reason)
			count += 1
	return count


# --- tickets (public API) -----------------------------------------------------------------------------


@transactional
def create_upload(
	user: str,
	device: str,
	epoch: int,
	app: str,
	filename: str,
	size: int,
	content_type: str | None,
	sha256: str | None,
) -> dict:
	from cloudy_core.storage import signing

	settings = get_settings()
	max_size = cint(settings.max_upload_size_gb) * GB
	if size > max_size:
		raise ApiError(
			413, "file_too_large", "File is larger than the maximum upload size", max_bytes=max_size
		)
	account = _lock_account(user)

	if sha256:
		ref = _dedup_shortcut(user, app, filename, content_type, size, sha256)
		if ref:
			return {"deduplicated": True, "ref": ref}

	# The cap limits uploads in progress, not reservations: a ticket a client never used (its answer was lost
	# when the app went to the background) or an open upload left idle no longer blocks new ones. Both stay
	# valid (resumable, reserved) until they expire. Open uploads report activity at most once a minute.
	now = now_datetime()
	active = cint(
		frappe.db.sql(
			"""select count(*) from `tabCloudy Upload Session` where user = %s and (
				(state = 'ticketed' and creation >= %s) or (state = 'open' and last_activity_at >= %s)
			) for update""",
			(
				user,
				add_to_date(now, minutes=-LIVE_TICKET_MINUTES),
				add_to_date(now, minutes=-LIVE_UPLOAD_MINUTES),
			),
		)[0][0]
	)
	if active >= cint(settings.max_parallel_uploads):
		raise ApiError(429, "too_many_uploads", "Too many uploads in progress", headers={"Retry-After": "30"})

	quota = quota_for(account)
	if quota and cint(account["used_bytes"]) + _active_reserved("user", user, lock=True) + size > quota:
		raise ApiError(413, "quota_exceeded", "Not enough storage quota for this file")

	vol = volume_state()
	if not vol["writable"]:
		raise ApiError(503, "storage_unavailable", "Storage is unavailable", reason=vol["reason"])
	locked = _lock("Cloudy Storage Volume", VOLUME, "name, free_bytes, floor_bytes")
	available = (
		cint(locked["free_bytes"])
		- cint(locked["floor_bytes"])
		- _active_reserved("volume", VOLUME, lock=True)
	)
	if size > available:
		raise ApiError(507, "insufficient_storage", "Not enough storage space on the server")

	now = now_datetime()
	ticket_minutes = min(cint(settings.upload_ticket_minutes) or 15, 15)
	upload_id = str(uuid.uuid7())
	reservation = frappe.get_doc(
		{
			"doctype": "Cloudy Storage Reservation",
			"user": user,
			"volume": VOLUME,
			"bytes": size,
			"upload": None,
			"state": "active",
		}
	).insert(ignore_permissions=True)
	frappe.get_doc(
		{
			"doctype": "Cloudy Upload Session",
			"name": upload_id,
			"user": user,
			"device": device,
			"epoch": epoch,
			"app": app,
			"filename": filename,
			"content_type": content_type,
			"size": size,
			"sha256": sha256,
			"state": "ticketed",
			"reservation": reservation.name,
			"ticket_expires_at": add_to_date(now, minutes=ticket_minutes),
			"last_activity_at": now,
		}
	).insert(ignore_permissions=True)
	reservation.db_set("upload", upload_id, update_modified=False)
	expires = int(time.time()) + ticket_minutes * 60  # epoch seconds (site datetimes are naive local time)
	ticket = signing.sign(
		{
			"typ": "upload",
			"jti": upload_id,
			"sub": user,
			"dev": device or "",
			"ep": epoch,
			"app": app,
			"size": size,
			"sha256": sha256 or "",
			"res": reservation.name,
			"exp": expires,
		}
	)
	audit.record("storage.upload_ticket_issued", subject=upload_id, app=app, size=size)
	return {"upload_id": upload_id, "ticket": ticket, "expires_at": expires}


def _dedup_shortcut(user, app, filename, content_type, size, sha256) -> dict | None:
	name = frappe.db.get_value(
		"Cloudy Blob",
		{"user": user, "sha256": sha256, "size": size, "state": ["in", LIVE_BLOB_STATES]},
		"name",
	)
	if not name:
		return None
	blob = _lock("Cloudy Blob", name, "name, state, size")
	if not blob or blob["state"] not in LIVE_BLOB_STATES:
		return None
	ref = _add_ref(blob, user, app, filename, content_type, "dedup", None)
	audit.record("storage.deduplicated", subject=ref.name, app=app)
	return ref_view(ref)


# --- references -----------------------------------------------------------------------------------------


def unreferenced_blobs(user: str) -> list[dict]:
	"""The user's stored files that no reference uses but that GC has not taken yet."""
	return frappe.db.sql(
		"""select b.name, b.size, b.creation, m.content_type
		from `tabCloudy Blob` b left join `tabCloudy Media Item` m on m.name = b.name
		where b.user = %s and b.state = 'gc_candidate'
			and not exists (select 1 from `tabCloudy Object Ref` r where r.`blob` = b.name)
		order by b.creation""",
		user,
		as_dict=True,
	)


def adopt_blob(user: str, blob_name: str, app: str, filename: str, content_type: str | None):
	"""Reference an unreferenced stored file of `user` again (recovery), in the caller's transaction.
	Refuses another user's file, a file that is already referenced and one GC has started on."""
	if app not in APPS:
		raise ValueError(f"unknown app {app}")
	blob = _lock("Cloudy Blob", blob_name, "name, user, state, size, object_key")
	if not blob or blob["user"] != user or blob["state"] not in LIVE_BLOB_STATES:
		raise ApiError(409, "blob_unavailable", "This stored file can no longer be recovered")
	if cint(frappe.db.sql("select count(*) from `tabCloudy Object Ref` where `blob` = %s", blob_name)[0][0]):
		raise ApiError(409, "blob_referenced", "This stored file is in use")
	ref = _add_ref(blob, user, app, filename, content_type, "recovered", None)
	audit.record("storage.recovered", subject=ref.name, app=app, blob=blob_name, size=cint(blob["size"]))
	return ref


def _add_ref(blob: dict, user: str, app: str, filename, content_type, source: str, upload):
	ref = frappe.get_doc(
		{
			"doctype": "Cloudy Object Ref",
			"blob": blob["name"],
			"user": user,
			"app": app,
			"filename": filename,
			"content_type": content_type,
			"size": blob["size"],
			"source": source,
			"upload": upload,
		}
	).insert(ignore_permissions=True)
	_recount(blob["name"])
	usage_changed(user)
	from cloudy_core.storage import media

	object_key = blob.get("object_key") or frappe.db.get_value("Cloudy Blob", blob["name"], "object_key")
	media.ensure_item(blob["name"], object_key, content_type)
	return ref


def _recount(blob_name: str) -> int:
	"""Set ref_count from the reference rows (the source of truth) and the matching state."""
	# Locking reads: a reference committed by a transaction we waited for must be counted (I-REF).
	count = cint(
		frappe.db.sql("select count(*) from `tabCloudy Object Ref` where `blob` = %s for update", blob_name)[
			0
		][0]
	)
	state = _lock("Cloudy Blob", blob_name, "state")["state"]
	values = {"ref_count": count}
	if count and state == "gc_candidate":
		values.update(state="committed", gc_marked_at=None)
	elif not count and state == "committed":
		values.update(state="gc_candidate", gc_marked_at=now_datetime())
	frappe.db.set_value("Cloudy Blob", blob_name, values, update_modified=True)
	return count


def get_ref(user: str, ref_id: str, scoped: bool = False):
	"""The person's own reference. `scoped`: also one that belongs to an app's item (internal use)."""
	ref = frappe.db.get_value(
		"Cloudy Object Ref",
		{"name": ref_id, "user": user},
		["name", "blob", "app", "filename", "content_type", "size", "creation", "source"],
		as_dict=True,
	)
	if not ref or (ref.app in SCOPED_APPS and not scoped):
		raise ApiError(404, "not_found", "Not found")  # also for other users' references (no oracle)
	return ref


def ref_view(ref) -> dict:
	blob = frappe.db.get_value("Cloudy Blob", ref.blob, ["sha256", "server_hashed", "state"], as_dict=True)
	return {
		"id": ref.name,
		"app": ref.app,
		"filename": ref.filename,
		"content_type": ref.content_type,
		"size": ref.size,
		"sha256": blob.sha256,
		"integrity": "server_hashed" if blob.server_hashed else "verified",
		"available": blob.state in LIVE_BLOB_STATES,
		"created_at": ref.creation,
		"source": ref.source,
	}


@transactional
def delete_ref(user: str, ref_id: str) -> None:
	drop_ref(user, ref_id)


def drop_ref(user: str, ref_id: str, release: bool = False) -> None:
	"""delete_ref inside the caller's transaction (an app deleting its records and references together).

	`release`: the owner deleted the item for good (confirmed permanent deletion, emptied trash, or the
	trash's retention ran out). When this was the stored file's last reference, its storage is
	released in this transaction and the collector deletes its bytes and derived files at its next
	pass, with no grace period or quarantine (D-150). Without it (account deletion, internal drops)
	the file waits `gc_grace_hours` as before."""
	ref = get_ref(user, ref_id, scoped=True)
	_lock_account(user)
	blob = _lock("Cloudy Blob", ref.blob, "name, user, size")
	if not blob:
		raise ApiError(404, "not_found", "Not found")
	frappe.db.delete("Cloudy Object Ref", ref.name)
	usage_changed(user)
	count = _recount(ref.blob)
	audit.record("storage.ref_deleted", subject=ref.name, app=ref.app)
	if release and not count and blob["user"] == user:
		_release_blob(blob)


def _release_blob(blob: dict) -> None:
	"""A stored file its owner deleted for good: no longer counted, deleted by the next GC pass. The
	caller holds the owner's account lock and the Blob lock, and has just found no reference left."""
	if _lock("Cloudy Blob", blob["name"], "state")["state"] != "gc_candidate":
		return
	frappe.db.set_value(
		"Cloudy Blob",
		blob["name"],
		{"state": "releasing", "released_at": now_datetime(), "release_attempts": 0, "release_error": None},
	)
	# Relative update: several files of one account are released in one transaction.
	frappe.db.sql(
		"update `tabCloudy Account` set used_bytes = greatest(0, cast(used_bytes as signed) - %s) where user = %s",
		(cint(blob["size"]), blob["user"]),
	)
	audit.record("storage.released", subject=blob["name"], size=cint(blob["size"]))
	usage_changed(blob["user"])


@transactional
def release_unreferenced(user: str | None = None, limit: int = 1000) -> dict:
	"""Apply the permanent-deletion policy (D-150) to files that already wait for GC because their
	owner deleted them for good before the policy existed: `gc_candidate` Blobs with no reference
	are released now instead of after the grace period. Owner-approved one-off (2026-12-08); `user`
	limits it to one account. References are recounted under the locks (I-REF)."""
	filters = [["state", "=", "gc_candidate"]]
	if user:
		filters.append(["user", "=", user])
	released, kept, size = 0, 0, 0
	for row in frappe.get_all("Cloudy Blob", filters=filters, fields=["name", "user"], limit=limit):
		_lock_owner(row.user)
		blob = _lock("Cloudy Blob", row.name, "name, user, size, state")
		if not blob or blob["state"] != "gc_candidate":
			continue
		if _recount(row.name):
			kept += 1
			continue
		_release_blob(blob)
		released += 1
		size += cint(blob["size"])
	audit.record("storage.released_backlog", released=released, kept=kept, size=size, scope=user or "all")
	return {"released": released, "kept": kept, "bytes": size}


@transactional
def copy_ref(user: str, ref_id: str, app: str) -> dict:
	"""A second reference to the same Blob (for example "send to Drive" from Lens): no new bytes."""
	return clone_ref(user, ref_id, app)


def clone_ref(user: str, ref_id: str, app: str) -> dict:
	"""copy_ref inside the caller's transaction."""
	ref = get_ref(user, ref_id)
	_lock_account(user)
	blob = _lock("Cloudy Blob", ref.blob, "name, state, size")
	if not blob or blob["state"] not in LIVE_BLOB_STATES:
		raise ApiError(409, "object_unavailable", "The file is no longer available")
	new = _add_ref(blob, user, app, ref.filename, ref.content_type, "copy", None)
	audit.record("storage.ref_copied", subject=new.name, source=ref.name, app=app)
	return ref_view(new)


# --- internal API (transfer service) ------------------------------------------------------------------


@transactional
def open_upload(upload_id: str, size: int) -> None:
	session = _lock_session(upload_id)
	if session["state"] != "ticketed":
		raise ApiError(409, "ticket_used", "Ticket already used")
	if get_datetime(session["ticket_expires_at"]) <= now_datetime():
		_close_session(session, "expired", "ticket_expired")
		_refuse(410, "ticket_expired", "Ticket expired")
	if cint(size) != cint(session["size"]):
		raise ApiError(400, "size_mismatch", "Size does not match the ticket")
	problem = upload_problem({**session, "state": "open"})
	if problem:
		_close_session(session, "revoked", problem)
		_refuse(403, problem, "Upload refused")
	now = now_datetime()
	frappe.db.set_value(
		"Cloudy Upload Session", upload_id, {"state": "open", "opened_at": now, "last_activity_at": now}
	)


@transactional
def check_upload(upload_id: str) -> dict | None:
	session = frappe.db.get_value(
		"Cloudy Upload Session", upload_id, [f.strip() for f in SESSION_FIELDS.split(",")], as_dict=True
	)
	if not session:
		raise ApiError(404, "upload_not_found", "Upload not found")
	if session["state"] == "committed":
		# The transfer service lost its record of the commit (crash after commit): tell it.
		return {
			"committed": {
				"ref_id": session["ref"],
				"blob_id": session["blob"],
				"sha256": frappe.db.get_value("Cloudy Blob", session["blob"], "sha256"),
			}
		}
	problem = upload_problem(session)
	if problem:
		if session["state"] in ACTIVE_SESSION_STATES:
			_close_session(_lock_session(upload_id), "revoked", problem)
			audit.record("storage.upload_revoked", subject=upload_id, reason=problem, outcome="denied")
		_refuse(403, problem, "Upload refused")
	now = now_datetime()
	if not session["last_activity_at"] or now - get_datetime(session["last_activity_at"]) > timedelta(
		seconds=60
	):
		frappe.db.set_value(
			"Cloudy Upload Session", upload_id, "last_activity_at", now, update_modified=False
		)


@transactional
def intent(upload_id: str, size: int, sha256: str, server_hashed: bool) -> dict:
	"""Finalisation step 3: record the Blob as pending before any bytes are placed (idempotent)."""
	session = frappe.db.get_value("Cloudy Upload Session", upload_id, "user")
	if not session:
		raise ApiError(404, "upload_not_found", "Upload not found")
	_lock_account(session)  # serialises the owner's finalisations (deduplication decisions)
	session = _lock_session(upload_id)
	if session["blob"]:
		blob = frappe.db.get_value(
			"Cloudy Blob", session["blob"], ["name", "object_key", "upload", "storage_path"], as_dict=True
		)
		return {
			"blob_id": blob.name,
			"object_key": blob.object_key,
			"object_path": layout.effective(blob.object_key, blob.storage_path),
			"dedup": blob.upload != upload_id,
		}
	problem = upload_problem(session)
	if problem:
		_close_session(session, "revoked", problem)
		_refuse(403, problem, "Upload refused")
	if cint(size) != cint(session["size"]):
		raise ApiError(400, "size_mismatch", "Size does not match the upload")
	rows = frappe.db.sql(
		"""select name, object_key, storage_path from `tabCloudy Blob` where user = %s and sha256 = %s and size = %s
		and state in ('committed', 'gc_candidate') limit 1 for update""",
		(session["user"], sha256, size),
		as_dict=True,
	)
	existing = rows[0] if rows else None
	if existing:
		frappe.db.set_value("Cloudy Upload Session", upload_id, "blob", existing.name)
		return {
			"blob_id": existing.name,
			"object_key": existing.object_key,
			"object_path": layout.effective(existing.object_key, existing.storage_path),
			"dedup": True,
		}
	key = str(uuid.uuid7())
	blob = frappe.get_doc(
		{
			"doctype": "Cloudy Blob",
			"user": session["user"],
			"object_key": key,
			"storage_path": layout.target_rel(
				key,
				session["user"],
				None
				if session["app"] in SCOPED_APPS
				else session["content_type"],  # never in the photo library
				session["filename"],
				upload=upload_id,
			),
			"size": size,
			"sha256": sha256,
			"state": "pending",
			"ref_count": 0,
			"server_hashed": int(bool(server_hashed)),
			"upload": upload_id,
			"volume": VOLUME,
		}
	).insert(ignore_permissions=True)
	frappe.db.set_value("Cloudy Upload Session", upload_id, "blob", blob.name)
	return {
		"blob_id": blob.name,
		"object_key": blob.object_key,
		"object_path": blob.storage_path,
		"dedup": False,
	}


@transactional
def commit(upload_id: str, blob_id: str, reconciled: bool = False) -> dict:
	"""Finalisation step 5: re-authorise, commit the Blob, create the reference, consume the
	reservation, in one transaction (idempotent: a retry returns the same reference)."""
	owner = frappe.db.get_value("Cloudy Upload Session", upload_id, "user")
	if not owner:
		raise ApiError(404, "upload_not_found", "Upload not found")
	account = _lock_account(owner)
	session = _lock_session(upload_id)
	if session["state"] == "committed":
		return {
			"ref_id": session["ref"],
			"blob_id": session["blob"],
			"sha256": frappe.db.get_value("Cloudy Blob", session["blob"], "sha256"),
		}
	if session["blob"] != blob_id:
		raise ApiError(409, "blob_mismatch", "Blob does not belong to this upload")
	problem = upload_problem(session)
	if problem:
		_close_session(session, "revoked", problem)
		audit.record("storage.upload_revoked", subject=upload_id, reason=problem, outcome="denied")
		_refuse(403, problem, "Upload refused")
	blob = _lock("Cloudy Blob", blob_id, "name, state, size, sha256, upload, user")
	if not blob or blob["user"] != session["user"]:
		raise ApiError(409, "blob_mismatch", "Blob does not belong to this upload")
	now = now_datetime()
	if blob["upload"] == upload_id:
		if blob["state"] != "pending":
			raise ApiError(409, "blob_unavailable", "Blob is not pending")
		twin = _committed_twin(blob)
		if twin:
			# The same bytes, uploaded at the same time, were committed after this upload's intent (D-167):
			# the reference goes to that file and this copy, never counted, is deleted by the collector.
			frappe.db.set_value(
				"Cloudy Blob",
				blob_id,
				{"state": "releasing", "released_at": now, "release_attempts": 0, "release_error": None},
			)
			frappe.db.set_value("Cloudy Upload Session", upload_id, "blob", twin)
			audit.record("storage.dedup_late", subject=twin, redundant=blob_id, size=cint(blob["size"]))
			blob_id = twin
			blob = _lock("Cloudy Blob", twin, "name, state, size, sha256, upload, user")
	if blob["upload"] == upload_id:
		frappe.db.set_value("Cloudy Blob", blob_id, {"state": "committed", "committed_at": now})
		frappe.db.set_value(
			"Cloudy Account", account["name"], "used_bytes", cint(account["used_bytes"]) + cint(blob["size"])
		)
		source = "upload"
	else:
		if blob["state"] not in LIVE_BLOB_STATES:  # deduplicated into a Blob that GC claimed meanwhile
			raise ApiError(409, "blob_unavailable", "Blob is no longer available")
		source = "dedup"
	ref = _add_ref(
		blob, session["user"], session["app"], session["filename"], session["content_type"], source, upload_id
	)
	# Apps attach the new reference to their own records in this transaction (Drive: the file node).
	# An ApiError refuses the commit, which rolls back and is reported to transfer as a refusal.
	for handler in frappe.get_hooks("cloudy_upload_committed"):
		frappe.get_attr(handler)(upload_id=upload_id, ref=ref, user=session["user"], app=session["app"])
	frappe.db.sql(
		"update `tabCloudy Storage Reservation` set state = 'consumed', modified = %s where name = %s and state = 'active'",
		(now, session["reservation"]),
	)
	frappe.db.set_value(
		"Cloudy Upload Session", upload_id, {"state": "committed", "ref": ref.name, "finalized_at": now}
	)
	audit.record(
		"storage.upload_committed",
		actor=session["user"],
		subject=ref.name,
		upload=upload_id,
		app=session["app"],
		size=cint(blob["size"]),
		deduplicated=source == "dedup",
		reconciled=reconciled,
	)
	_notify_commit(session, account, cint(blob["size"]) if source == "upload" else 0)
	return {"ref_id": ref.name, "blob_id": blob_id, "sha256": blob["sha256"]}


def _committed_twin(blob: dict) -> str | None:
	"""A live stored file of the same owner with the same bytes (SHA-256 verified by transfer, and size),
	oldest first. The caller holds the owner's account lock, which serialises finalisations: of two
	uploads of the same bytes, the second to commit finds the first."""
	rows = frappe.db.sql(
		"""select name from `tabCloudy Blob` where user = %s and sha256 = %s and size = %s and name <> %s
		and state in ('committed', 'gc_candidate') order by committed_at, name limit 1 for update""",
		(blob["user"], blob["sha256"], blob["size"], blob["name"]),
	)
	return rows[0][0] if rows else None


QUOTA_WARNING_PERCENT = 90


def _notify_commit(session: dict, account: dict, added: int) -> None:
	"""Notifications for a committed upload: one "upload finished" per app, coalesced while unread (server
	imports have no device and report their own result), and a warning when this upload crosses
	QUOTA_WARNING_PERCENT of the quota."""
	from cloudy_core import notifications

	user, app = session["user"], session["app"]
	if session.get("device") and app in ("lens", "drive"):
		notifications.notify(
			user, f"{app}.upload.completed", {"count": 1}, f"/{app}", group_key=f"{app}.upload.completed"
		)
	quota = quota_for(account)
	if quota and added:
		before = cint(account["used_bytes"]) * 100 // quota
		after = (cint(account["used_bytes"]) + added) * 100 // quota
		if before < QUOTA_WARNING_PERCENT <= after:
			notifications.notify(
				user,
				"storage.quota.warning",
				{"percent": min(after, 100)},
				"/",
				group_key="storage.quota.warning",
			)


@transactional
def fail_upload(upload_id: str, reason: str, state: str = "failed") -> None:
	session = _lock("Cloudy Upload Session", upload_id, SESSION_FIELDS)
	if not session or session["state"] in ("committed",):
		return
	if session["state"] in ACTIVE_SESSION_STATES:
		_close_session(session, state, reason)
	elif session.get("blob"):
		_close_session(session, session["state"], reason)
	audit.record(
		f"storage.upload_{state}",
		actor=session["user"],
		subject=upload_id,
		reason=reason,
		outcome="failure" if state == "failed" else "success",
	)


@transactional
def cancel_upload(user: str, upload_id: str) -> None:
	session = _lock_session(upload_id)
	if session["user"] != user:
		raise ApiError(404, "upload_not_found", "Upload not found")
	if session["state"] == "committed":
		raise ApiError(409, "upload_committed", "Upload is already committed")
	if session["state"] in ACTIVE_SESSION_STATES:
		_close_session(session, "cancelled", "cancelled_by_user")
		audit.record("storage.upload_cancelled", subject=upload_id)


def states(upload_ids: list[str]) -> dict:
	found = dict(
		frappe.get_all(
			"Cloudy Upload Session",
			filters={"name": ["in", upload_ids or [""]]},
			fields=["name", "state"],
			as_list=True,
		)
	)
	return {i: found.get(i, "unknown") for i in upload_ids}


def pending_blobs() -> list[dict]:
	now = now_datetime()
	rows = frappe.get_all(
		"Cloudy Blob",
		filters={"state": "pending"},
		fields=["name", "upload", "object_key", "storage_path", "size", "sha256", "creation"],
		limit=500,
	)
	return [
		{
			"blob_id": r.name,
			"upload_id": r.upload,
			"object_key": r.object_key,
			"object_path": layout.effective(r.object_key, r.storage_path),
			"size": r.size,
			"sha256": r.sha256,
			"age_seconds": int((now - get_datetime(r.creation)).total_seconds()),
		}
		for r in rows
	]


def reconcile_objects(keys: list[str], started_at) -> dict:
	"""Compare the object area with the Blob table. Unknown objects are returned for quarantine;
	live Blobs created before the scan whose object is absent are marked missing."""
	on_disk = set(keys)
	known = set()
	for chunk in (keys[i : i + 500] for i in range(0, len(keys), 500)):
		known.update(frappe.get_all("Cloudy Blob", filters={"object_key": ["in", chunk]}, pluck="object_key"))
	unknown = sorted(on_disk - known)
	missing = []
	for blob in frappe.get_all(
		"Cloudy Blob",
		# The transfer service reports UTC; compare in the site's time zone (stored values are naive).
		filters=[
			["state", "in", LIVE_BLOB_STATES],
			["committed_at", "is", "set"],
			["committed_at", "<", to_system(started_at)],
		],
		fields=["name", "object_key"],
	):
		if blob.object_key not in on_disk:
			frappe.db.set_value("Cloudy Blob", blob.name, "state", "missing")
			missing.append(blob.name)
	if missing:
		audit.record("storage.objects_missing", outcome="failure", count=len(missing), blobs=missing[:20])
	return {"unknown": unknown, "missing": missing}


GC_PAUSE_KEY = "cloudy:storage:gc_paused_until"  # legacy cache pause, read only to honour an old one


def pause_gc(seconds: int) -> dict:
	"""Backups and maintenance stop the collector with a durable hold (storage/holds.py)."""
	from cloudy_core.storage import holds

	return holds.acquire("maintenance", seconds, name=holds.MAINTENANCE_HOLD, note="pause_gc")


def resume_gc() -> None:
	from cloudy_core.storage import holds

	holds.release(holds.MAINTENANCE_HOLD)
	frappe.cache.delete_value(GC_PAUSE_KEY)


def gc_held() -> bool:
	"""`cloudy_gc_hold` in site_config.json stops the collector durably: set before deploying a
	collector change, removed once its backlog is approved."""
	return bool(cint(frappe.conf.get("cloudy_gc_hold")))


@transactional
def gc_claim(limit: int) -> dict:
	from cloudy_core.storage import holds

	idle = {"quarantine": [], "purge": [], "delete": [], "paused": True}
	if gc_held():
		return {**idle, "held": True}
	if not holds.claim_lock():  # another claim is running
		return idle
	try:
		until = frappe.cache.get_value(GC_PAUSE_KEY)
		if holds.active() or (until and float(until) > time.time()):
			return idle
		return _gc_claim(limit)
	finally:
		holds.claim_unlock()


def _gc_claim(limit: int) -> dict:
	from cloudy_core.storage import holds

	settings = get_settings()
	grace = add_to_date(now_datetime(), hours=-cint(settings.gc_grace_hours))
	# Claims whose result never came back (transfer or Core restarted mid-batch) are handed out again;
	# transfer reports a file it had already moved as quarantined (idempotent).
	quarantine = [
		{
			"blob_id": r.name,
			"object_key": r.object_key,
			"object_path": layout.effective(r.object_key, r.storage_path),
		}
		for r in frappe.db.sql(
			"""select name, object_key, storage_path from `tabCloudy Blob`
			where state = 'quarantining' and modified < %s order by modified limit %s""",
			(add_to_date(now_datetime(), minutes=-holds.CLAIM_TTL_MINUTES), limit),
			as_dict=True,
		)
	]
	if quarantine:  # in flight again: a hold waits for this batch like any other
		frappe.db.sql(
			"update `tabCloudy Blob` set modified = %s where name in %s and state = 'quarantining'",
			(now_datetime(), tuple(q["blob_id"] for q in quarantine)),
		)
	for name in frappe.get_all(
		"Cloudy Blob",
		filters=[
			["state", "=", "gc_candidate"],
			["gc_marked_at", "is", "set"],
			["gc_marked_at", "<=", grace],
			["storage_prev", "is", "not set"],
		],
		pluck="name",
		order_by="gc_marked_at asc, name asc",
		limit=limit,
	):
		item, failure = _isolated(lambda name=name: _claim_candidate(name))
		if failure:
			_item_failed("candidate", name, failure)
		elif item:
			quarantine.append(item)
	delete = _claim_released(limit)
	retention = add_to_date(now_datetime(), days=-cint(settings.quarantine_retention_days))
	purge = [
		{"blob_id": r.name, "object_key": r.object_key}
		for r in frappe.get_all(
			"Cloudy Blob",
			filters=[
				["state", "=", "quarantined"],
				["quarantined_at", "is", "set"],
				["quarantined_at", "<=", retention],
			],
			fields=["name", "object_key"],
			order_by="quarantined_at asc, name asc",
			limit=limit,
		)
	]
	return {"quarantine": quarantine, "purge": purge, "delete": delete, "paused": False}


def _claim_candidate(name: str) -> dict | None:
	"""Move one unreferenced Blob past its grace period to quarantine (the bytes stay recoverable
	for `quarantine_retention_days`). Its owner's usage drops now; an erased owner has none."""
	owner = frappe.db.get_value("Cloudy Blob", name, "user")
	account = _lock_owner(owner)
	blob = _lock("Cloudy Blob", name, "name, state, size, object_key, storage_path")
	if not blob or blob["state"] != "gc_candidate":
		return None
	if relocate.busy_for_gc(name):  # being moved: collected once the move has finished
		return None
	if _recount(name):  # a reference appeared after the candidate was marked: keep it (I-REF)
		return None
	frappe.db.set_value("Cloudy Blob", name, "state", "quarantining")
	if account:
		frappe.db.set_value(
			"Cloudy Account",
			account["name"],
			"used_bytes",
			max(0, cint(account["used_bytes"]) - cint(blob["size"])),
		)
	return {
		"blob_id": name,
		"object_key": blob["object_key"],
		"object_path": layout.effective(blob["object_key"], blob["storage_path"]),
	}


MEDIA_LEASES = (
	"leased_until",
	"tile_leased_until",
	"meta_leased_until",
	"play_leased_until",
	"motion_leased_until",
)


def _claim_released(limit: int) -> list[dict]:
	"""Files deleted for good, for transfer to delete now (objects and derived files). A file a media
	worker is still processing waits for the lease to end, so no derived file is written after the
	deletion. A reference found under the lock (never expected) restores the file instead (I-REF)."""
	now = now_datetime()
	leased = " or ".join(f"m.`{c}` > %(now)s" for c in MEDIA_LEASES)
	names = frappe.db.sql(
		f"""select b.name from `tabCloudy Blob` b left join `tabCloudy Media Item` m on m.name = b.name
		where b.state = 'releasing' and coalesce(b.storage_prev, '') = '' and not coalesce({leased}, 0)
		order by b.release_attempts, b.released_at, b.name limit %(limit)s""",
		{"now": now, "limit": cint(limit)},
		pluck=True,
	)
	out = []
	for name in names:
		item, failure = _isolated(lambda name=name: _claim_release(name))
		if failure:
			_item_failed("released", name, failure)
		elif item:
			out.append(item)
	return out


def _claim_release(name: str) -> dict | None:
	_lock_owner(frappe.db.get_value("Cloudy Blob", name, "user"))  # lock order: account, then Blob
	blob = _lock("Cloudy Blob", name, "name, user, state, size, object_key, storage_path")
	if not blob or blob["state"] != "releasing" or relocate.busy_for_gc(name):
		return None
	if cint(
		frappe.db.sql("select count(*) from `tabCloudy Object Ref` where `blob` = %s for update", name)[0][0]
	):
		frappe.db.set_value("Cloudy Blob", name, {"state": "gc_candidate", "released_at": None})
		_recount(name)
		frappe.db.sql(
			"update `tabCloudy Account` set used_bytes = used_bytes + %s where user = %s",
			(cint(blob["size"]), blob["user"]),
		)
		audit.record("storage.release_reverted", outcome="failure", subject=name)
		return None
	return {
		"blob_id": name,
		"object_key": blob["object_key"],
		"object_path": layout.effective(blob["object_key"], blob["storage_path"]),
	}


@transactional
def gc_done(
	quarantined: list[str],
	purged: list[str],
	missing: list[str],
	deleted: list[str] | None = None,
	failed: list[dict] | None = None,
) -> None:
	"""What transfer did with a claim. `deleted`: released files whose bytes and derived files are
	gone (or were already absent). `failed`: [{blob_id, error}] released files transfer could not
	delete; they stay `releasing`, keep the error for the storage page and are claimed again."""
	now = now_datetime()
	deleted, failed = deleted or [], failed or []
	for name in deleted:
		frappe.db.sql(
			"""update `tabCloudy Blob` set state = 'deleted', deleted_at = %s, release_error = null
			where name = %s and state = 'releasing'""",
			(now, name),
		)
	for item in failed:
		frappe.db.sql(
			"""update `tabCloudy Blob` set release_attempts = release_attempts + 1, release_error = %s
			where name = %s and state = 'releasing'""",
			((item.get("error") or "unknown error")[:500], item.get("blob_id")),
		)
	for name in quarantined:
		frappe.db.sql(
			"update `tabCloudy Blob` set state = 'quarantined', quarantined_at = %s where name = %s and state = 'quarantining'",
			(now, name),
		)
	for name in purged:
		frappe.db.sql(
			"update `tabCloudy Blob` set state = 'deleted', deleted_at = %s where name = %s and state = 'quarantined'",
			(now, name),
		)
	for name in missing:
		frappe.db.sql(
			"update `tabCloudy Blob` set state = 'missing' where name = %s and state = 'quarantining'", name
		)
	from cloudy_core.storage import media

	media.forget(purged + deleted)
	if quarantined or purged or missing or deleted:
		audit.record(
			"storage.gc",
			quarantined=len(quarantined),
			purged=len(purged),
			missing=len(missing),
			deleted=len(deleted),
		)
	if failed:
		audit.record(
			"storage.release_failed",
			outcome="failure",
			count=len(failed),
			error=(failed[0].get("error") or "")[:200],
		)


@transactional
def report_volume(report: dict) -> None:
	values = {
		"storage_id": (report.get("storage_id") or "")[:64],
		"fs_uuid": (report.get("fs_uuid") or "")[:64],
		"ready": int(bool(report.get("ready"))),
		"writable": int(bool(report.get("writable"))),
		"reason": (report.get("reason") or "")[:64],
		"detail": (report.get("detail") or "")[:255],
		"total_bytes": cint(report.get("total_bytes")),
		"free_bytes": cint(report.get("free_bytes")),
		"floor_bytes": cint(report.get("floor_bytes")),
		# Older transfer services do not send these; 0 then means "not reported".
		"used_bytes": cint(report.get("used_bytes")),
		"fs_reserved_bytes": cint(report.get("reserved_bytes")),
		"checked_at": now_datetime(),
	}
	if frappe.db.exists("Cloudy Storage Volume", VOLUME):
		previous = frappe.db.get_value("Cloudy Storage Volume", VOLUME, ["ready", "writable"], as_dict=True)
		frappe.db.set_value("Cloudy Storage Volume", VOLUME, values, update_modified=False)
		if (previous.ready, previous.writable) != (values["ready"], values["writable"]):
			audit.record(
				"storage.volume_state_changed",
				outcome="success" if values["writable"] else "failure",
				ready=bool(values["ready"]),
				writable=bool(values["writable"]),
				reason=values["reason"],
			)
	else:
		frappe.get_doc({"doctype": "Cloudy Storage Volume", "volume_name": VOLUME, **values}).insert(
			ignore_permissions=True
		)


def ref_readable_by(ref_id: str, user: str) -> bool:
	"""Whether an app grants `user` read access to another user's reference (Drive sharing)."""
	return any(frappe.get_attr(h)(ref_id=ref_id, user=user) for h in frappe.get_hooks("cloudy_ref_readable"))


def session_tag(sid: str | None) -> str:
	"""Identifies a session inside link tokens without exposing its id or its stored hash."""
	from frappe.sessions import hash_sid

	if not sid or sid == "Guest":
		return ""
	return hashlib.sha256(b"cloudy-link-session\n" + hash_sid(sid).encode()).hexdigest()[:32]


def _session_live(device: str, user: str, tag: str) -> bool:
	"""The device's current session is the one the link was issued in, and it has not expired."""
	from frappe.sessions import get_expired_threshold

	marker = frappe.db.get_value(
		"Cloudy Device", {"name": device, "user": user, "status": "active"}, "session_hash"
	)
	if marker and marker.startswith("app:"):
		# Native app: the link's token family is still live. It is the app's own family or a companion
		# family of the same device (the Files extension, oauth.companion), never another device's.
		from cloudy_core.identity import oauth

		if not tag:
			return False
		for family in oauth.live_families(device):
			digest = hashlib.sha256(b"cloudy-link-session\napp:" + family.encode()).hexdigest()[:32]
			if hmac.compare_digest(digest, tag):
				return True
		return False
	row = frappe.db.sql(
		"""select d.session_hash from `tabCloudy Device` d join `tabSessions` s on s.sid = d.session_hash
		where d.name = %s and d.user = %s and s.lastupdate > %s""",
		(device, user, get_expired_threshold()),
	)
	if not row or not tag:
		return False
	return hmac.compare_digest(
		hashlib.sha256(b"cloudy-link-session\n" + row[0][0].encode()).hexdigest()[:32], tag
	)


def check_access(
	ref_id: str, object_key: str, user: str, device: str, epoch: int, session: str = "", link: str = ""
) -> None:
	"""Re-authorise a download or derived-image request (cached by the transfer service for a few
	seconds): the reference is live and readable by the user, and the link's device, session epoch and
	session are still valid, so signing out, revoking a device, deleting or unsharing end the link."""
	row = frappe.db.sql(
		"""select r.user, r.app, b.state, b.object_key from `tabCloudy Object Ref` r
		join `tabCloudy Blob` b on b.name = r.blob where r.name = %s""",
		ref_id,
		as_dict=True,
	)
	if not row or row[0].object_key != object_key or row[0].state not in LIVE_BLOB_STATES:
		raise ApiError(404, "not_found", "Not found")
	if link:  # through a share link: the link is active and the reference is inside what it shares
		from cloudy_core import links

		if device or not links.covers(link, ref_id, user):
			raise ApiError(403, "download_revoked", "Access revoked")
	elif (row[0].user != user or row[0].app in SCOPED_APPS) and not ref_readable_by(ref_id, user):
		raise ApiError(404, "not_found", "Not found")
	problem = upload_problem(
		{
			"state": "open",
			"user": user,
			"device": device or None,
			"epoch": epoch,
			"app": frappe.db.get_value("Cloudy Object Ref", ref_id, "app"),
		}
	)
	if problem or (device and not _session_live(device, user, session)):
		raise ApiError(403, "download_revoked", "Access revoked")


# --- scheduled ------------------------------------------------------------------------------------------


def expire_uploads() -> int:
	"""Upload expiration (tusd has none): unused tickets and inactive sessions release their reservations."""
	settings = get_settings()
	now = now_datetime()
	idle = add_to_date(now, hours=-cint(settings.upload_idle_hours))
	expired = 0
	for name in frappe.get_all(
		"Cloudy Upload Session",
		filters=[
			["state", "=", "ticketed"],
			["ticket_expires_at", "is", "set"],
			["ticket_expires_at", "<", now],
		],
		pluck="name",
	) + frappe.get_all(
		"Cloudy Upload Session",
		filters=[["state", "=", "open"], ["last_activity_at", "is", "set"], ["last_activity_at", "<", idle]],
		pluck="name",
	):
		session = _lock("Cloudy Upload Session", name, SESSION_FIELDS)
		if session and session["state"] in ACTIVE_SESSION_STATES:
			_close_session(session, "expired", "inactive")
			expired += 1
		frappe.db.commit()
	if expired:
		audit.record("storage.uploads_expired", count=expired)
		audit.flush()
		frappe.db.commit()
	return expired
