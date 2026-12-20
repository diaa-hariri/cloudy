"""One My Drive root per account (D-176).

Nothing in the schema prevented a second root: roots have no parent and no live name, so the per-folder
unique name index does not apply, and `root_of`'s re-read inside REPEATABLE READ could miss a root another
request had just committed (the owner's account got two on 2026-12-12). Now:

- `root_owner`, a stored generated column (the owner for a root, NULL otherwise), carries a unique index, so
  the database refuses a second root whatever the timing;
- `root_of` reads under a lock (a locking read sees the latest committed rows) and treats a refused insert as
  "another request created it";
- installations that already have duplicates keep working (the newest root is the one in use, as before)
  until `repair(apply=True)` removes the extra roots. It removes only roots that are provably empty and
  unreferenced, and the index is created by the next migration once no duplicate is left.
"""

from __future__ import annotations

import frappe
from cloudy_core import audit

INDEX = "drive_node_one_root"


def ensure_index() -> bool:
	"""Create the generated column and its unique index; False (and nothing changed) while duplicates exist."""
	cols = {r[0] for r in frappe.db.sql("show columns from `tabDrive Node`")}
	if "root_owner" not in cols:
		frappe.db.sql_ddl(
			"""alter table `tabDrive Node` add column `root_owner` varchar(140)
			as (case when is_root = 1 then owner_user end) persistent"""
		)
	if frappe.db.sql("show index from `tabDrive Node` where Key_name = %s", INDEX):
		return True
	if duplicates():
		return False
	frappe.db.sql_ddl(f"alter table `tabDrive Node` add unique index `{INDEX}` (`root_owner`)")
	return True


def duplicates() -> dict[str, list[str]]:
	"""Accounts with more than one root: owner -> root ids, newest (the one in use) first."""
	rows = frappe.db.sql(
		"""select owner_user, name from `tabDrive Node` where is_root = 1
		order by owner_user, creation desc, name desc"""
	)
	found: dict[str, list[str]] = {}
	for owner, name in rows:
		found.setdefault(owner, []).append(name)
	return {owner: names for owner, names in found.items() if len(names) > 1}


def _references(node_id: str) -> dict[str, int]:
	"""Everything that could point at a root: children (trash included), versions, shares, favourites, links,
	uploads waiting to land in it."""
	count = lambda doctype, field: frappe.db.count(doctype, {field: node_id})  # noqa: E731
	refs = {
		"children": count("Drive Node", "parent_node"),
		"versions": count("Drive Version", "node"),
		"grants": count("Drive Grant", "node"),
		"favorites": count("Drive Favorite", "node"),
		"pending_uploads": frappe.db.count(
			"Drive Upload", {"parent_node": node_id, "result_node": ["is", "not set"]}
		),
	}
	refs["links"] = frappe.db.count("Cloudy Share Link", {"target_id": node_id})
	return refs


def repair(apply: bool = False) -> list[dict]:
	"""Plan (default) or remove extra roots. For each account the newest root stays; another root is removed
	only when nothing refers to it. Anything else is reported and left alone for a person to look at."""
	report = []
	for owner, roots in duplicates().items():
		keep, extra = roots[0], roots[1:]
		for root in extra:
			refs = _references(root)
			empty = not any(refs.values())
			entry = {"owner": owner, "keep": keep, "root": root, "references": refs, "removable": empty}
			if apply and empty:
				frappe.db.delete("Drive Node", root)
				frappe.db.delete("Drive Change", {"node": root})
				entry["removed"] = True
				audit.record("drive.duplicate_root_removed", subject=owner, root=root, kept=keep)
			report.append(entry)
	if apply:
		frappe.db.commit()
		ensure_index()
	return report
