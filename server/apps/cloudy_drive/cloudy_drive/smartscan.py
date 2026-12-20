"""Drive's side of Smart Scan (D-192): files read where they are, default folders, linked documents.

Agenda and Tempo keep a Drive file id, never a copy. Every look at a linked document goes through here with the
viewer's own permission: linking or sharing a record never grants access to the file.
"""

from __future__ import annotations

import frappe
from cloudy_core.api.router import ApiError

from cloudy_drive import drive


def scan_file(user: str, node_id: str) -> dict:
	"""Core hook `cloudy_scan_file`: the stored bytes of a file `user` can open, for an analysis."""
	n = drive.require(node_id, user, "viewer")
	if n.kind != "file" or n.trashed or not n.current_version:
		raise ApiError(409, "not_a_file", "Only a file in place can be read")
	ref = frappe.db.get_value("Drive Version", n.current_version, "ref")
	blob = frappe.db.get_value("Cloudy Object Ref", ref, "blob") if ref else None
	if not blob:
		raise ApiError(409, "object_unavailable", "The file is no longer available")
	return {"blob": blob, "content_type": n.content_type, "title": n.title}


def scan_folder(user: str, node_id: str) -> dict:
	"""Core hook `cloudy_scan_folder`: a default folder for saved originals, as `user` can use it now."""
	n = drive.node(node_id) if node_id else None
	role = drive.role_on(n, user) if n else None
	if not n or n.kind != "folder" or n.trashed or drive.ROLES.get(role or "", 0) < drive.ROLES["editor"]:
		return {"id": node_id, "name": None, "available": False}
	return {"id": n.name, "name": n.title, "available": True}


def document(user: str, node_id: str) -> dict:
	"""Core hook `cloudy_document_view`: a linked document for one viewer. Unavailable (deleted, in the trash,
	or not shared with this viewer) shows only that, never its name."""
	n = drive.node(node_id) if node_id else None
	if not n or n.kind != "file" or n.trashed or not drive.role_on(n, user):
		return {"id": node_id, "available": False}
	v = drive.view(n, user)
	return {
		"id": n.name,
		"available": True,
		"name": v["name"],
		"content_type": v["content_type"],
		"size": v["size"],
		"parent_id": v["parent_id"],
		"thumb": v.get("thumb"),
		"preview": v.get("preview"),
	}
