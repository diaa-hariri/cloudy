"""Object reconciliation in bounded pages (storage review of 2026-12-12, A3 and A5).

The transfer service walks the object area and asks about at most `PAGE` files per call, then pages
through the live Blobs to find missing files: memory stays flat however large the library grows.

- unknown: a file whose key has no Blob at all (never placed by an upload in progress: finalisation
  records the Blob before it places bytes). Quarantined, never deleted.
- stray: a second name of a known object that no record points to (an interrupted move). Removed when
  it is the same file as the recorded name, otherwise quarantined.
- missing: a live Blob, committed before the scan began, whose recorded file is absent.

Files younger than `MIN_AGE_SECONDS` are never judged, and a scan stands down when a storage hold is
active or was taken after it began (files may have moved meanwhile).

Quarantine expiry: files in quarantine without a Blob that governs them (orphans, refused uploads,
integrity failures, collector files whose record was removed) are deleted after the quarantine
retention period, unless their key belongs to a live Blob whose recorded file is missing: those bytes
may be the only copy and are reported instead.
"""

from __future__ import annotations

import frappe
from frappe.utils import cint, get_datetime, now_datetime

from cloudy_core import audit
from cloudy_core.settings import get_settings
from cloudy_core.storage import holds, layout
from cloudy_core.timeutil import to_system

PAGE = 1000
MIN_AGE_SECONDS = 3600
LIVE = ("committed", "gc_candidate", "pending", "releasing", "missing")


def check(objects: list[dict], started_at) -> dict:
	"""Judge one page of files found on disk: [{key, path, age}]."""
	if holds.held_since(to_system(started_at)):
		return {"held": True, "unknown": [], "stray": []}
	objects = [o for o in objects[:PAGE] if layout.valid_rel(o.get("key", ""), o.get("path"))]
	keys = list({o["key"] for o in objects})
	rows = {
		r.object_key: r
		for r in frappe.db.sql(
			"""select object_key, state, storage_path, storage_prev, storage_target, relocate_leased_until
			from `tabCloudy Blob` where object_key in %s""",
			(tuple(keys or [""]),),
			as_dict=True,
		)
	}
	now = now_datetime()
	unknown, stray = [], []
	for o in objects:
		if cint(o.get("age")) < MIN_AGE_SECONDS:
			continue
		row = rows.get(o["key"])
		if not row:
			unknown.append({"key": o["key"], "path": o["path"]})
			continue
		recorded = _recorded(o["key"], row, now)
		if o["path"] not in recorded:
			stray.append(
				{
					"key": o["key"],
					"path": o["path"],
					"recorded": layout.effective(o["key"], row.storage_path) if row.state in LIVE else "",
				}
			)
	return {"held": False, "unknown": unknown, "stray": stray}


def _recorded(key: str, row, now) -> set[str]:
	if row.state == "quarantining":  # claimed by the collector, which moves it next: never an orphan
		return {layout.effective(key, row.storage_path)}
	if row.state not in LIVE:
		return set()  # quarantined or deleted: no name may remain in the served area
	names = {layout.effective(key, row.storage_path)}
	if row.storage_prev:
		names.add(row.storage_prev)
	if row.storage_target and row.relocate_leased_until and get_datetime(row.relocate_leased_until) > now:
		names.add(row.storage_target)  # a link in progress
	return names


def live_page(after: str, limit: int, started_at) -> dict:
	"""Live Blobs committed before the scan began, in key order, with the name that must exist."""
	if holds.held_since(to_system(started_at)):
		return {"held": True, "items": [], "next": ""}
	limit = max(1, min(cint(limit) or PAGE, PAGE))
	rows = frappe.db.sql(
		"""select object_key, storage_path from `tabCloudy Blob`
		where state in ('committed', 'gc_candidate', 'releasing') and committed_at < %s and object_key > %s
		order by object_key limit %s""",
		(to_system(started_at), after or "", limit),
	)
	items = [{"key": k, "path": layout.effective(k, p)} for k, p in rows]
	return {"held": False, "items": items, "next": items[-1]["key"] if len(items) == limit else ""}


def mark_missing(keys: list[str], started_at) -> dict:
	if holds.held_since(to_system(started_at)):
		return {"held": True, "missing": []}
	missing = []
	for blob in frappe.get_all(
		"Cloudy Blob",
		filters=[
			["object_key", "in", keys[:PAGE] or [""]],
			["state", "in", ["committed", "gc_candidate", "releasing"]],
			["committed_at", "is", "set"],
			["committed_at", "<", to_system(started_at)],
		],
		pluck="name",
	):
		frappe.db.set_value("Cloudy Blob", blob, "state", "missing")
		missing.append(blob)
	if missing:
		audit.record("storage.objects_missing", outcome="failure", count=len(missing), blobs=missing[:20])
	return {"held": False, "missing": missing}


def quarantine_check(items: list[dict]) -> dict:
	"""Which quarantined files may be deleted: [{key, kind}] -> per item an action.
	`purge`: no record governs the file and the retention period applies (transfer checks the age);
	`keep`: a Blob governs it (the collector purges it) or a scan is held;
	`report`: its key belongs to a live Blob: possibly the only copy of its bytes."""
	retention = cint(get_settings().quarantine_retention_days)
	if holds.active():
		return {"retention_days": retention, "actions": ["keep"] * len(items)}
	keys = list({i.get("key") for i in items[:PAGE] if layout.KEY_RE.match(i.get("key") or "")})
	states = dict(
		frappe.db.sql(
			"select object_key, state from `tabCloudy Blob` where object_key in %s", (tuple(keys or [""]),)
		)
	)
	actions = []
	for i in items[:PAGE]:
		state = states.get(i.get("key"))
		if state in ("quarantining", "quarantined") and i.get("kind") == "gc":
			actions.append("keep")
		elif state in LIVE:
			actions.append("report")
		else:
			actions.append("purge")
	return {"retention_days": retention, "actions": actions}


def quarantine_purged(count: int, reported: list[str]) -> None:
	if count:
		audit.record("storage.quarantine_expired", count=cint(count))
	if reported:
		audit.record(
			"storage.quarantine_live_copy", outcome="failure", count=len(reported), keys=reported[:20]
		)
