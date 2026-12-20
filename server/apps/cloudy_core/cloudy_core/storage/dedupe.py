"""Stored files kept twice (D-167).

Before D-167, two uploads of the same bytes by one account that finalised at the same time could both be
committed as separate files (a large import could leave such pairs). Uploads no longer do (engine.commit
joins the first file). `report` lists the pairs still stored twice, read-only; `merge` keeps the oldest file
of each group, moves every reference to it (apps repoint their own records through the
`cloudy_blob_merged` hook, Lens its assets) and releases the other copy, whose bytes the collector deletes.
Nothing a user sees disappears: each reference, and each Lens asset, stays; only the second copy of the
bytes goes. Merging is an owner decision:

	bench --site SITE execute cloudy_core.storage.dedupe.report
	bench --site SITE execute cloudy_core.storage.dedupe.merge --kwargs "{'confirm': 'merge-duplicate-files'}"
"""

from __future__ import annotations

import frappe
from frappe.utils import cint, now_datetime

from cloudy_core import audit
from cloudy_core.storage.engine import _lock, _lock_account, _recount, transactional, usage_changed

CONFIRM = "merge-duplicate-files"


def groups(user: str | None = None) -> list[dict]:
	"""Sets of live stored files with the same owner, SHA-256 and size; the first is the one kept."""
	rows = frappe.db.sql(
		f"""select b.user, b.sha256, b.size, group_concat(b.name order by b.committed_at, b.name) names
		from `tabCloudy Blob` b where b.state in ('committed', 'gc_candidate') and coalesce(b.sha256, '') <> ''
		{"and b.user = %(user)s" if user else ""}
		group by b.user, b.sha256, b.size having count(*) > 1""",
		{"user": user},
		as_dict=True,
	)
	return [{"user": r.user, "size": cint(r.size), "blobs": r.names.split(",")} for r in rows]


def report(user: str | None = None) -> dict:
	"""What `merge` would do, changing nothing: per group the file kept, the copies released, and the
	references each copy holds. No file names or hashes (the output may be shared)."""
	out = []
	for g in groups(user):
		refs = {
			b: frappe.db.sql(
				"select app, count(*) from `tabCloudy Object Ref` where `blob` = %s group by app", b
			)
			for b in g["blobs"]
		}
		out.append(
			{
				"keep": g["blobs"][0],
				"release": g["blobs"][1:],
				"size": g["size"],
				"refs": {b: dict((a, cint(n)) for a, n in rows) for b, rows in refs.items()},
			}
		)
	freed = sum(g["size"] * len(g["release"]) for g in out)
	result = {
		"groups": len(out),
		"copies": sum(len(g["release"]) for g in out),
		"freed_bytes": freed,
		"detail": out,
	}
	print(frappe.as_json(result))
	return result


def merge(confirm: str = "", user: str | None = None) -> dict:
	"""Merge every group (see the module). Refuses without `confirm` = CONFIRM. One transaction per group:
	a group that fails is rolled back and reported, the others are merged."""
	if confirm != CONFIRM:
		frappe.throw(f"merging releases stored copies: pass confirm='{CONFIRM}' (run report first)")
	merged, failed = [], []
	for g in groups(user):
		for redundant in g["blobs"][1:]:
			try:
				merge_pair(g["blobs"][0], redundant)
				merged.append(redundant)
			except Exception as e:
				failed.append({"blob": redundant, "error": f"{type(e).__name__}: {e}"[:200]})
	result = {"released": len(merged), "failed": failed}
	print(frappe.as_json(result))
	return result


@transactional
def merge_pair(keep: str, redundant: str) -> None:
	owner = frappe.db.get_value("Cloudy Blob", keep, "user")
	_lock_account(owner)  # lock order: account, then Blobs (as uploads and the collector)
	a = _lock("Cloudy Blob", keep, "name, user, state, size, sha256")
	b = _lock("Cloudy Blob", redundant, "name, user, state, size, sha256")
	live = ("committed", "gc_candidate")
	if not (a and b and keep != redundant and a["state"] in live and b["state"] in live):
		raise ValueError("both files must be stored")
	if (a["user"], a["sha256"], cint(a["size"])) != (b["user"], b["sha256"], cint(b["size"])) or not a[
		"sha256"
	]:
		raise ValueError("the files differ")
	moved = cint(
		frappe.db.sql("select count(*) from `tabCloudy Object Ref` where `blob` = %s for update", redundant)[
			0
		][0]
	)
	frappe.db.sql(
		"update `tabCloudy Object Ref` set `blob` = %s, modified = %s where `blob` = %s",
		(keep, now_datetime(), redundant),
	)
	for handler in frappe.get_hooks("cloudy_blob_merged"):
		frappe.get_attr(handler)(old=redundant, new=keep, user=owner)
	_recount(keep)
	frappe.db.set_value(
		"Cloudy Blob",
		redundant,
		{
			"state": "releasing",
			"ref_count": 0,
			"released_at": now_datetime(),
			"release_attempts": 0,
			"release_error": None,
		},
	)
	# The released copy was counted (committed); the bytes kept are counted once.
	frappe.db.sql(
		"update `tabCloudy Account` set used_bytes = greatest(0, cast(used_bytes as signed) - %s) where user = %s",
		(cint(b["size"]), owner),
	)
	usage_changed(owner)
	audit.record("storage.dedup_merged", subject=keep, released=redundant, size=cint(b["size"]), refs=moved)
