"""Documents linked to Agenda and Tempo records (D-192): a Drive file id, looked up for each viewer.

Apps store only the id. Drive answers through the `cloudy_document_view` hook with the viewer's own permission,
so a shared appointment or reminder never opens the file to someone Drive does not let in. Without Drive the
link shows as unavailable; deleting a record never touches the file.
"""

from __future__ import annotations

import frappe

from cloudy_core.api.router import ApiError


def view(user: str, node_id: str | None) -> dict | None:
	if not node_id:
		return None
	from cloudy_core.apps import access_for

	hooks = frappe.get_hooks("cloudy_document_view")
	if not hooks or not access_for(user).get("drive"):
		return {"id": node_id, "available": False}
	return frappe.get_attr(hooks[-1])(user, node_id)


def views(user: str, node_ids: list[str | None]) -> dict[str, dict]:
	return {i: view(user, i) for i in dict.fromkeys(n for n in node_ids if n)}


def require_linkable(user: str, node_id: str | None) -> str | None:
	"""Only a document the person can open may be linked to their record."""
	if not node_id:
		return None
	v = view(user, node_id)
	if not v or not v.get("available"):
		raise ApiError(404, "document_unavailable", "This document is not available", field="document")
	return node_id
