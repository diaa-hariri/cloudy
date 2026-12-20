"""Drive integrity snapshot, taken before and after a data repair (D-176 backfill, duplicate-root repair).

`snapshot(owner)` summarises what a repair must never change for an account: the folder tree (ids, parents,
names, kinds), file identities and contents (current version, SHA-256, size, every version), the trash state,
permissions (grants) and share links. Each part is a count and a SHA-256 over its rows in a stable order, so
two snapshots compare in constant size and no file name or content leaves the database in the report.

Deliberately excluded: original file times (what the backfill sets), `metadata_version` and `updated_at`
(raised by any metadata change), and empty root folders (what the root repair removes; reported apart as
`roots`). `compare(before, after)` lists the parts that differ.

Read-only. Use on Production only within an approved repair plan:
	bench --site cloudy.localhost execute cloudy_drive.integrity.snapshot --kwargs "{'owner': '<user>'}"
"""

from __future__ import annotations

import hashlib

import frappe

PARTS = {
	# Non-root nodes: the tree and file identities (root folders are reported apart, below).
	"tree": """select n.name, coalesce(n.parent_node, ''), n.kind, coalesce(n.title, ''), n.trashed
		from `tabDrive Node` n where n.owner_user = %(owner)s and n.is_root = 0 order by n.name""",
	"contents": """select n.name, coalesce(n.current_version, ''), coalesce(n.sha256, ''), coalesce(n.size, 0)
		from `tabDrive Node` n where n.owner_user = %(owner)s and n.kind = 'file' order by n.name""",
	"versions": """select v.name, v.node, v.number, coalesce(v.sha256, ''), coalesce(v.size, 0), coalesce(v.ref, '')
		from `tabDrive Version` v join `tabDrive Node` n on n.name = v.node
		where n.owner_user = %(owner)s order by v.name""",
	"grants": """select g.name, g.node, g.user, g.role from `tabDrive Grant` g
		join `tabDrive Node` n on n.name = g.node where n.owner_user = %(owner)s order by g.name""",
	"links": """select l.name, l.target_id, coalesce(l.revoked_at, ''), coalesce(l.expires_at, ''), l.allow_download from `tabCloudy Share Link` l
		join `tabDrive Node` n on n.name = l.target_id
		where l.target_type = 'drive_node' and n.owner_user = %(owner)s order by l.name""",
	# Children of every root, by root: moving content between roots would show here.
	"root_children": """select c.name, c.parent_node from `tabDrive Node` c
		join `tabDrive Node` r on r.name = c.parent_node and r.is_root = 1
		where r.owner_user = %(owner)s order by c.name""",
}


def _digest(rows) -> str:
	h = hashlib.sha256()
	for row in rows:
		h.update("\x1f".join("" if v is None else str(v) for v in row).encode())
		h.update(b"\x1e")
	return h.hexdigest()


def snapshot(owner: str) -> dict:
	out: dict = {"owner": owner, "parts": {}}
	for part, sql in PARTS.items():
		rows = frappe.db.sql(sql, {"owner": owner})
		out["parts"][part] = {"count": len(rows), "sha256": _digest(rows)}
	roots = frappe.db.sql(
		"""select r.name, (select count(*) from `tabDrive Node` c where c.parent_node = r.name) from `tabDrive Node` r
		where r.owner_user = %s and r.is_root = 1""",
		owner,
	)
	out["roots"] = {"count": len(roots), "empty": sum(1 for _, children in roots if not children)}
	return out


def compare(before: dict, after: dict) -> list[str]:
	"""Parts that differ between two snapshots of the same account (an empty list: nothing changed)."""
	return [p for p in PARTS if before["parts"].get(p) != after["parts"].get(p)]
