"""Backfill of original modification times for files migrated from another cloud service before D-176.

Input: JSON lines `{"node_id", "sha256", "size", "modified_at"}` produced on the host from the verified
migration manifest by `tools/drive/backfill-times-export.py` (which reads the manifest read-only). Each line
is applied only when the file still is exactly what was migrated:

- the node exists, is a file of `owner`, not deleted;
- its current content has the manifest's SHA-256 and size (a file edited since is left alone);
- it has no original modification time yet (nothing is overwritten).

`run(path, owner)` only plans and reports. `run(..., apply=True)` sets `file_modified_at` on the file and on
the matching version, raises `metadata_version` and writes a journal entry so apps and the Files app show
the date; `updated_at` (when Cloudy last changed the file) is not touched. Idempotent: a second run finds
nothing to do. Production use needs the owner's approval of the dry-run report.
"""

from __future__ import annotations

import json

import frappe
from cloudy_core import audit
from frappe.utils import cint

from cloudy_drive import drive

REASONS = ("missing", "not_owner", "not_a_file", "content_changed", "already_set", "bad_time", "ok")


def _plan(line: dict, owner: str) -> tuple[str, dict | None]:
	n = drive.node(line.get("node_id") or "")
	if not n:
		return "missing", None
	if n.owner_user != owner:
		return "not_owner", None
	if n.kind != "file" or not n.current_version:
		return "not_a_file", None
	if (n.sha256 or "") != (line.get("sha256") or "-") or cint(n.size) != cint(line.get("size")):
		return "content_changed", None
	if n.file_modified_at:
		return "already_set", None
	times = drive.file_times(line.get("modified_at"), None)
	if not times:
		return "bad_time", None
	return "ok", {"node": n, "time": times["file_modified_at"]}


def run(path: str, owner: str, apply: bool = False) -> dict:
	counts = dict.fromkeys(REASONS, 0)
	examples: dict[str, list[str]] = {}
	with open(path, encoding="utf-8") as f:
		for raw in f:
			if not raw.strip():
				continue
			line = json.loads(raw)
			reason, plan = _plan(line, owner)
			counts[reason] += 1
			if reason != "ok":
				examples.setdefault(reason, [])
				if len(examples[reason]) < 5:
					examples[reason].append(line.get("node_id"))  # ids only: no names or paths in reports
				continue
			if apply:
				n = plan["node"]
				frappe.db.set_value(
					"Drive Node",
					n.name,
					{"file_modified_at": plan["time"], "metadata_version": cint(n.metadata_version) + 1},
					update_modified=False,
				)
				frappe.db.set_value(
					"Drive Version",
					n.current_version,
					"file_modified_at",
					plan["time"],
					update_modified=False,
				)
				drive.journal(n.owner_user, "upsert", n.name, n.parent_node)
	if apply:
		audit.record(
			"drive.file_times_backfilled",
			subject=owner,
			applied=counts["ok"],
			skipped=sum(counts.values()) - counts["ok"],
		)
		frappe.db.commit()
	return {"apply": apply, "counts": counts, "examples": examples}
