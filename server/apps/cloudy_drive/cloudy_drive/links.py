"""Share links for Drive (hook `cloudy_share_targets`): a file, or a folder with everything below it.
Visitors see names, sizes, types, dates and previews; never the owner's e-mail, favorites or grants."""

from __future__ import annotations

import frappe
from cloudy_core.api.router import ApiError

from cloudy_drive import drive


def _gone():
	return ApiError(410, "link_unavailable", "This link is no longer available")


def describe(owner: str, target_id: str) -> dict:
	n = drive.node(target_id)
	if not n or n.owner_user != owner or n.trashed or n.is_root:
		raise ApiError(404, "not_found", "Not found")
	return {"app": "drive", "title": n.title, "kind": n.kind}


def _inside(row, n) -> bool:
	return bool(n) and not n.trashed and (n.name == row.target_id or row.target_id in drive.ancestor_ids(n))


def covers(row, ref_id: str) -> bool:
	for version, node_id in frappe.db.sql("select name, node from `tabDrive Version` where ref = %s", ref_id):
		n = drive.node(node_id)
		if _inside(row, n) and n.current_version == version:
			return True
	return False


def _public(nodes: list, owner: str) -> list[dict]:
	media = drive._thumbnails(nodes, owner)  # links are bound to the share link of this request
	out = []
	for n in nodes:
		m = media.get(n.name, {})
		out.append(
			{
				"id": n.name,
				"name": n.title,
				"kind": n.kind,
				"size": int(n.size or 0) if n.kind == "file" else None,
				"content_type": n.content_type,
				"updated_at": n.updated_at,
				"thumb": m.get("thumb"),
				"preview": m.get("preview"),
				"play": m.get("play"),
				"doc": m.get("doc"),
				"doc_status": m.get("_doc_status"),
			}
		)
	return out


def content(row, params: dict) -> dict:
	root = drive.node(row.target_id)
	if not _inside(row, root):
		raise _gone()
	if root.kind == "file":
		return {"kind": "file", "item": _public([root], row.owner_user)[0]}
	folder = drive.node(params["folder"]) if params.get("folder") else root
	if not _inside(row, folder) or folder.kind != "folder":
		raise ApiError(404, "not_found", "Not found")
	items, total = drive.children(folder, "name", False, 1000, 0)
	path = drive.ancestor_ids(folder)
	trail = path[path.index(root.name) :] if root.name in path else [folder.name]
	names = dict(frappe.db.sql("select name, title from `tabDrive Node` where name in %s", (tuple(trail),)))
	return {
		"kind": "folder",
		"folder": {"id": folder.name, "name": folder.title},
		"breadcrumbs": [{"id": i, "name": names.get(i, "")} for i in trail],
		"items": _public(items, row.owner_user),
		"total": total,
	}


def download_ref(row, item_id: str | None):
	n = drive.node(item_id or row.target_id)
	if not _inside(row, n) or n.kind != "file" or not n.current_version:
		raise ApiError(404, "not_found", "Not found")
	ref_id = frappe.db.get_value("Drive Version", n.current_version, "ref")
	ref = frappe.db.get_value(
		"Cloudy Object Ref", ref_id, ["name", "blob", "filename", "content_type"], as_dict=True
	)
	if not ref:
		raise ApiError(404, "not_found", "Not found")
	return ref, n.title


def archive_entries(row, params: dict) -> tuple[str, list[tuple[str, str]]]:
	root = drive.node(row.target_id)
	if not _inside(row, root):
		raise _gone()
	if root.kind == "file":
		ref, title = download_ref(row, None)
		return title.rsplit(".", 1)[0], [(ref.name, title)]
	folder = drive.node(params["folder"]) if params.get("folder") else root
	if not _inside(row, folder) or folder.kind != "folder":
		raise ApiError(404, "not_found", "Not found")
	return folder.title, drive.archive_files(folder)
