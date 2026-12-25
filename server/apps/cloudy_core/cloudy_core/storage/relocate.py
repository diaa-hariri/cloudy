"""Crash-safe relocation of stored objects (storage review of 2026-12-12).

A photo is placed when it is uploaded; its capture date may change later (the file's own metadata is
read after the upload, the owner corrects a date, a Live Photo is paired) and existing installations
move from the legacy layout. Every move is the same three steps, each idempotent:

1. link:   Core records the target (`storage_target`); the transfer service gives the file a second
           name there (a hard link on the same file system: no copy, the bytes never change).
2. switch: once the link is reported, Core makes the new name authoritative (`storage_path`) and keeps
           the old one in `storage_prev`. Downloads and jobs that still use the old name keep working.
3. unlink: after `GRACE_MINUTES`, the transfer service removes the old name, only if the recorded
           name is the same file.

A crash at any point leaves at least one recorded name holding the bytes; a step is simply retried.
The collector leaves a Blob alone while it is being moved, and moves never run during a backup hold.
"""

from __future__ import annotations

import frappe
from frappe.utils import add_to_date, cint, now_datetime

from cloudy_core import audit
from cloudy_core.storage import holds, layout

GRACE_MINUTES = 15
LEASE_MINUTES = 10
MEDIA_LEASES = (
	"leased_until",
	"tile_leased_until",
	"meta_leased_until",
	"play_leased_until",
	"motion_leased_until",
)


def request(blob: str) -> str | None:
	"""Recompute where a Blob belongs and record the move if it changed (in the caller's transaction).
	Returns the target, or None when the Blob is where it belongs."""
	row = frappe.db.get_value(
		"Cloudy Blob",
		blob,
		["name", "user", "object_key", "state", "storage_path", "storage_target", "committed_at"],
		as_dict=True,
	)
	if not row or row.state != "committed":
		return None
	content_type, filename = _type_and_name(blob)
	target = layout.target_rel(
		row.object_key, row.user, content_type, filename, blob=blob, committed=row.committed_at
	)
	current = layout.effective(row.object_key, row.storage_path)
	if target == current:
		if row.storage_target:
			frappe.db.set_value("Cloudy Blob", blob, "storage_target", "", update_modified=False)
		return None
	if target != row.storage_target:
		frappe.db.set_value(
			"Cloudy Blob",
			blob,
			{"storage_target": target, "relocate_attempts": 0, "relocate_error": ""},
			update_modified=False,
		)
	return target


def _type_and_name(blob: str) -> tuple[str | None, str | None]:
	"""Type and original name from the oldest reference (all references share the bytes). A file only an app's item
	uses (Flow) has no type here: it stays out of the photo library's folders."""
	from cloudy_core.storage.engine import SCOPED_APPS

	ref = frappe.db.sql(
		"""select content_type, filename, app from `tabCloudy Object Ref` where `blob` = %s
		order by app in %s, creation asc limit 1""",
		(blob, SCOPED_APPS),
		as_dict=True,
	)
	if ref:
		return None if ref[0].app in SCOPED_APPS else ref[0].content_type, ref[0].filename
	up = frappe.db.get_value("Cloudy Blob", blob, "upload")
	if up:
		return frappe.db.get_value("Cloudy Upload Session", up, ["content_type", "filename"]) or (None, None)
	return None, None


def paused() -> bool:
	"""Moves stop while a backup or maintenance hold is active (a snapshot must see a stable area)."""
	return any(h.purpose != "migration" for h in holds.active())


def claim(limit: int) -> dict:
	if paused():
		return {"link": [], "unlink": [], "paused": True}
	now = now_datetime()
	leased = " or ".join(f"m.`{c}` > %(now)s" for c in MEDIA_LEASES)
	names = frappe.db.sql(
		f"""select b.name from `tabCloudy Blob` b left join `tabCloudy Media Item` m on m.name = b.name
		where b.storage_target > '' and coalesce(b.storage_prev, '') = '' and b.state = 'committed'
		and (b.relocate_leased_until is null or b.relocate_leased_until < %(now)s)
		and not coalesce({leased}, 0)
		order by b.relocate_attempts, b.name limit %(limit)s""",
		{"now": now, "limit": cint(limit)},
		pluck=True,
	)
	link = []
	for name in names:
		if any(frappe.get_attr(h)(name) for h in frappe.get_hooks("cloudy_blob_busy")):
			continue  # an app's worker reads its files now (faces, search, text)
		row = frappe.db.sql(
			"""select name, object_key, storage_path, storage_target, state from `tabCloudy Blob`
			where name = %s for update""",
			name,
			as_dict=True,
		)[0]
		if row.state != "committed" or not row.storage_target:
			continue
		if not layout.valid_rel(row.object_key, row.storage_target):
			_fail(name, "invalid target")
			continue
		frappe.db.set_value(
			"Cloudy Blob",
			name,
			"relocate_leased_until",
			add_to_date(now, minutes=LEASE_MINUTES),
			update_modified=False,
		)
		link.append(
			{
				"blob_id": name,
				"object_key": row.object_key,
				"from": layout.effective(row.object_key, row.storage_path),
				"to": row.storage_target,
			}
		)
	unlink = [
		{
			"blob_id": r.name,
			"object_key": r.object_key,
			"path": r.storage_prev,
			"keep": layout.effective(r.object_key, r.storage_path),
		}
		for r in frappe.db.sql(
			"""select name, object_key, storage_path, storage_prev from `tabCloudy Blob`
			where storage_prev > '' and storage_prev_since < %s order by storage_prev_since limit %s""",
			(add_to_date(now, minutes=-GRACE_MINUTES), cint(limit)),
			as_dict=True,
		)
	]
	return {"link": link, "unlink": unlink, "paused": False}


def report(linked: list[dict], unlinked: list[dict], failed: list[dict]) -> dict:
	switched = removed = 0
	for item in linked or []:
		row = frappe.db.sql(
			"""select name, object_key, storage_path, storage_target, storage_prev from `tabCloudy Blob`
			where name = %s for update""",
			item.get("blob_id"),
			as_dict=True,
		)
		if not row:
			continue
		row = row[0]
		current = layout.effective(row.object_key, row.storage_path)
		to = item.get("to")
		if not layout.valid_rel(row.object_key, to) or row.storage_prev:
			continue
		if current == to:
			continue  # a repeated report
		if current != item.get("from"):
			continue  # the Blob changed meanwhile: the stray name is found by the orphan scan
		values = {
			"storage_path": to,
			"storage_prev": current,
			"storage_prev_since": now_datetime(),
			"relocate_leased_until": None,
			"relocate_attempts": 0,
			"relocate_error": "",
		}
		if row.storage_target == to:
			values["storage_target"] = ""
		frappe.db.set_value("Cloudy Blob", row.name, values, update_modified=False)
		switched += 1
	for item in unlinked or []:
		name = item.get("blob_id")
		if frappe.db.get_value("Cloudy Blob", name, "storage_prev") == item.get("path"):
			frappe.db.set_value(
				"Cloudy Blob", name, {"storage_prev": "", "storage_prev_since": None}, update_modified=False
			)
			removed += 1
	for item in failed or []:
		_fail(item.get("blob_id"), str(item.get("error") or "failed"))
	return {"switched": switched, "removed": removed, "failed": len(failed or [])}


def _fail(name: str, error: str) -> None:
	attempts = cint(frappe.db.get_value("Cloudy Blob", name, "relocate_attempts")) + 1
	frappe.db.set_value(
		"Cloudy Blob",
		name,
		{
			"relocate_attempts": attempts,
			"relocate_error": error[:140],
			# backs off up to a day, so a persistent problem never spins
			"relocate_leased_until": add_to_date(now_datetime(), minutes=min(2**attempts, 1440)),
		},
		update_modified=False,
	)
	if attempts in (1, 5, 10):
		audit.record("storage.relocate_failed", outcome="failure", subject=name, error=error[:140])


def busy_for_gc(name: str) -> bool:
	"""The collector waits while a Blob is being moved or still has a second name."""
	row = frappe.db.get_value(
		"Cloudy Blob", name, ["storage_prev", "relocate_leased_until", "storage_target"], as_dict=True
	)
	if not row:
		return False
	if row.storage_prev:
		return True
	return bool(
		row.storage_target and row.relocate_leased_until and row.relocate_leased_until > now_datetime()
	)


def status() -> dict:
	rows = frappe.db.sql(
		"""select
			sum(storage_target > '') as pending,
			sum(storage_prev > '') as unlinking,
			sum(relocate_attempts > 0) as failing,
			sum(coalesce(storage_path, '') = '' and state in ('committed', 'gc_candidate', 'quarantined')) as legacy
		from `tabCloudy Blob`""",
		as_dict=True,
	)[0]
	return {k: cint(v) for k, v in rows.items()}


# --- migration of an existing installation (cloudy.sh storage-migrate) ------------------------------------


def _live_batches(size: int = 500):
	after = ""
	while True:
		after_clause = "and name > %(after)s" if after else ""
		rows = frappe.db.sql(
			f"""select name, object_key, storage_path from `tabCloudy Blob`
			where state = 'committed' {after_clause} order by name limit %(size)s""",
			{"after": after, "size": size},
			as_dict=True,
		)
		if not rows:
			return
		yield rows
		after = rows[-1].name


def plan() -> dict:
	"""What a migration would do, without changing anything."""
	counts = {"objects": 0, "legacy": 0, "to_move": 0, "in_place": 0}
	for rows in _live_batches():
		for r in rows:
			counts["objects"] += 1
			counts["legacy"] += int(
				layout.effective(r.object_key, r.storage_path) == layout.legacy_rel(r.object_key)
			)
			content_type, filename = _type_and_name(r.name)
			user, committed = frappe.db.get_value("Cloudy Blob", r.name, ["user", "committed_at"])
			target = layout.target_rel(
				r.object_key, user, content_type, filename, blob=r.name, committed=committed
			)
			counts["to_move" if target != layout.effective(r.object_key, r.storage_path) else "in_place"] += 1
	return {**counts, **{f"now_{k}": v for k, v in status().items()}}


def migrate() -> dict:
	"""Record the target of every live object that is not where it belongs; the transfer service then
	moves them in the background (link, switch, unlink). Resumable: run again after an interruption."""
	queued = 0
	for rows in _live_batches():
		for r in rows:
			queued += int(bool(request(r.name)))
		frappe.db.commit()
	audit.record("storage.migration_queued", count=queued)
	frappe.db.commit()
	return {"queued": queued, **status()}


def rollback() -> dict:
	"""Move every live object back to the legacy layout (the same crash-safe steps)."""
	queued = 0
	for rows in _live_batches():
		for r in rows:
			legacy = layout.legacy_rel(r.object_key)
			if layout.effective(r.object_key, r.storage_path) != legacy:
				frappe.db.set_value(
					"Cloudy Blob",
					r.name,
					{"storage_target": legacy, "relocate_attempts": 0, "relocate_error": ""},
					update_modified=False,
				)
				queued += 1
		frappe.db.commit()
	audit.record("storage.migration_rollback_queued", count=queued)
	frappe.db.commit()
	return {"queued": queued, **status()}


def active_leases() -> int:
	"""Worker jobs still running (media, faces, search, text): a derived-file migration waits for none."""
	now = now_datetime()
	media_leases = " or ".join(f"`{c}` > %(now)s" for c in MEDIA_LEASES)
	n = cint(
		frappe.db.sql(f"select count(*) from `tabCloudy Media Item` where {media_leases}", {"now": now})[0][0]
	)
	if frappe.db.table_exists("Lens Asset"):
		n += cint(
			frappe.db.sql(
				"""select count(*) from `tabLens Asset` where faces_leased_until > %(now)s
				or clip_leased_until > %(now)s or ocr_leased_until > %(now)s""",
				{"now": now},
			)[0][0]
		)
	return n
