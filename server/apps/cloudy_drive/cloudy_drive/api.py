"""Drive API routes (all require Drive access; every item check is in cloudy_drive.drive)."""

from __future__ import annotations

import frappe
from cloudy_core.api.router import ApiError, ApiRequest, ApiResponse, Route
from cloudy_core.api.schema import BOOLEAN, UPLOAD_SOURCE, obj, string
from cloudy_core.storage import status as storage_status
from frappe.utils import cint

from cloudy_drive import drive

ID = {"type": "string", "pattern": r"[0-9a-f-]{36}", "minLength": 36, "maxLength": 36}
NAME = string(1, 255)
DATETIME = string(10, 40)
SHA256 = {"type": "string", "pattern": r"[0-9a-f]{64}", "minLength": 64, "maxLength": 64}
JOURNAL_DAYS = 90


def status(_request: ApiRequest):
	storage = storage_status()
	return {
		"app": "drive",
		"ready": storage["ready"],
		"blocked_by": None if storage["ready"] else "storage",
		"storage_ready": storage["ready"],
	}


# --- browsing --------------------------------------------------------------------------------------------


def root(request: ApiRequest):
	return drive.view(drive.root_of(request.user), request.user)


def get_node(request: ApiRequest):
	n = drive.require(request.params["id"], request.user)
	return {**drive.view(n, request.user), "breadcrumbs": drive.breadcrumbs(n, request.user)}


def list_children(request: ApiRequest):
	q = request.query
	n = drive.require(request.params["id"], request.user)
	if n.kind != "folder":
		raise ApiError(409, "not_a_folder", "Not a folder")
	limit, offset = q.get("limit", 500), q.get("offset", 0)
	rows, total = drive.children(n, q.get("sort", "name"), q.get("order") == "desc", limit, offset)
	# Children inherit the folder's role; an explicit grant on a child can only raise it.
	return {
		"folder": {
			**drive.view(n, request.user),
			"breadcrumbs": drive.breadcrumbs(n, request.user),
			"content": drive.content_summary(n),
		},
		"items": drive.views(rows, request.user, None if n.role != "owner" else "owner"),
		"total": total,
		"next_offset": offset + limit if offset + limit < total else None,
	}


def _collection(rows, user):
	where = drive.locations(rows, user)
	return {"items": [{**v, "location": where.get(v["id"], [])} for v in drive.views(rows, user)]}


def large_files(request: ApiRequest):
	return _collection(drive.large_files(request.user), request.user)


def search(request: ApiRequest):
	return _collection(drive.search(request.user, request.query["q"]), request.user)


def recent(request: ApiRequest):
	return _collection(drive.recent(request.user), request.user)


def favorites(request: ApiRequest):
	return _collection(drive.favorites(request.user), request.user)


def shared(request: ApiRequest):
	return _collection(drive.shared_with_me(request.user), request.user)


def trash_list(request: ApiRequest):
	return _collection(drive.list_trash(request.user), request.user)


def counts(request: ApiRequest):
	return drive.counts(request.user)


def usage(request: ApiRequest):
	from cloudy_core.storage import engine

	return {**engine.usage(request.user), **drive.space_usage(request.user)}


# --- changes ---------------------------------------------------------------------------------------------


def changes(request: ApiRequest):
	"""The caller's space journal after `cursor` (0 = from the start). 410 when the cursor is older
	than the retained journal: re-enumerate, keep pending local operations (DS-7)."""
	cursor = request.query.get("cursor", 0)
	limit = request.query.get("limit", 500)
	floor = cint(frappe.db.get_default("cloudy_drive_journal_floor"))
	if cursor < floor:
		raise ApiError(410, "cursor_expired", "The change cursor expired; list the Drive again")
	rows = frappe.get_all(
		"Drive Change",
		filters={"space_user": request.user, "name": [">", cursor]},
		fields=["name", "op", "node", "parent_node", "at"],
		order_by="name asc",
		limit=limit + 1,
	)
	more = len(rows) > limit
	rows = rows[:limit]
	nodes = {}
	ids = list({r.node for r in rows if r.op != "delete"})
	if ids:
		found = frappe.db.sql(
			f"select {drive.NODE_FIELDS} from `tabDrive Node` where name in %s", (tuple(ids),), as_dict=True
		)
		nodes = {v["id"]: v for v in drive.views(found, request.user, "owner")}
	out = []
	for r in rows:
		item = nodes.get(r.node)
		if r.op == "delete" or not item or item["trashed"]:
			out.append({"op": "delete", "id": r.node, "parent_id": r.parent_node, "seq": cint(r.name)})
		else:
			out.append({"op": r.op, "id": r.node, "node": item, "seq": cint(r.name)})
	last = cint(rows[-1].name) if rows else max(cursor, latest_cursor(request.user))
	return {"changes": out, "cursor": last, "has_more": more}


def latest_cursor(user: str) -> int:
	return cint(
		frappe.db.sql("select coalesce(max(name), 0) from `tabDrive Change` where space_user = %s", user)[0][
			0
		]
	)


def changes_latest(request: ApiRequest):
	return {"cursor": latest_cursor(request.user)}


def purge_journal() -> None:
	"""Scheduled: journal rows older than 90 days go; cursors before them get 410."""
	cutoff = frappe.utils.add_to_date(frappe.utils.now_datetime(), days=-JOURNAL_DAYS)
	newest_old = cint(
		frappe.db.sql("select coalesce(max(name), 0) from `tabDrive Change` where at < %s", cutoff)[0][0]
	)
	if newest_old:
		frappe.db.set_default("cloudy_drive_journal_floor", str(newest_old))
		frappe.db.delete("Drive Change", {"name": ["<=", newest_old]})


# --- changes to items ------------------------------------------------------------------------------------


def create_folder(request: ApiRequest):
	b = request.body
	n = drive.create_folder(request.user, b["parent_id"], b["name"], b.get("client_op_id"), b.get("color"))
	return ApiResponse(drive.view(n, request.user), 201)


def update_node(request: ApiRequest):
	b = request.body
	if "name" not in b and "parent_id" not in b and "color" not in b:
		raise ApiError(
			400,
			"validation_error",
			"Invalid request",
			errors=[{"field": "name", "message": "or parent_id or color is required"}],
		)
	n = drive.update(
		request.user,
		request.params["id"],
		b.get("name"),
		b.get("parent_id"),
		b.get("version"),
		color=b.get("color"),
		set_color="color" in b,
	)
	return drive.view(n, request.user)


def trash_node(request: ApiRequest):
	return drive.view(drive.trash(request.user, request.params["id"]), request.user)


def restore_node(request: ApiRequest):
	return drive.view(drive.restore(request.user, request.params["id"]), request.user)


def delete_node(request: ApiRequest):
	drive.delete_forever(request.user, request.params["id"])
	return ApiResponse(None, 204)


def empty_trash(request: ApiRequest):
	return {"deleted": drive.empty_trash(request.user)}


def copy_node(request: ApiRequest):
	b = request.body
	n = drive.copy(request.user, request.params["id"], b["parent_id"], b.get("name"))
	return ApiResponse(drive.view(n, request.user), 201)


def favorite(request: ApiRequest):
	drive.set_favorite(request.user, request.params["id"], request.method == "PUT")
	return ApiResponse(None, 204)


# --- content ---------------------------------------------------------------------------------------------


def _version_ref(n, version_id: str | None):
	if n.kind != "file":
		raise ApiError(409, "not_a_file", "Folders are downloaded as files one by one")
	vid = version_id or n.current_version
	ref_id = frappe.db.get_value("Drive Version", {"name": vid, "node": n.name}, "ref") if vid else None
	if not ref_id:
		raise ApiError(404, "not_found", "Not found")
	return frappe.db.get_value(
		"Cloudy Object Ref", ref_id, ["name", "blob", "app", "filename", "content_type", "size"], as_dict=True
	)


def download(request: ApiRequest):
	from cloudy_core.api.storage import download_link

	b = request.body or {}
	n = drive.require(request.params["id"], request.user)
	ref = _version_ref(n, b.get("version_id"))
	audit_download(n, b.get("version_id"))
	return download_link(request.user, ref, bool(b.get("attachment")), filename=n.title)


def content(request: ApiRequest):
	"""302 to a fresh link, usable as an <img>, <video> or <audio> source."""
	from cloudy_core.api.storage import download_link

	n = drive.require(request.params["id"], request.user)
	ref = _version_ref(n, None)
	audit_download(n, None)
	link = download_link(request.user, ref, request.query.get("attachment") == "1", filename=n.title)
	return ApiResponse(None, 302, {"Location": link["url"], "Cache-Control": "no-store"})


def archive(request: ApiRequest):
	from cloudy_core.storage import archive as zip_archive

	title, entries = drive.archive_entries(request.user, request.body["ids"])
	return zip_archive.issue(request.user, title, entries)


def audit_download(n, version_id):
	if n.role != "owner":  # owners reading their own files are not audited; shared reads are
		from cloudy_core import audit

		audit.record("drive.shared_download", subject=n.name, owner=n.owner_user, version=version_id)


def versions(request: ApiRequest):
	n = drive.require(request.params["id"], request.user)
	if n.kind != "file":
		raise ApiError(409, "not_a_file", "Only files have versions")
	return {"versions": drive.version_list(n)}


def activity(request: ApiRequest):
	return {"activity": drive.activity(drive.require(request.params["id"], request.user))}


def restore_version(request: ApiRequest):
	n = drive.restore_version(request.user, request.params["id"], request.params["version_id"])
	return drive.view(n, request.user)


# --- uploads ---------------------------------------------------------------------------------------------


def start_upload(request: ApiRequest):
	"""Check the destination, then ask Core for a transfer ticket. The file appears in its folder
	when the last byte is committed (Core hook), even if the browser is gone by then."""
	from cloudy_core.api.storage import _device_epoch, clean_content_type

	b = request.body
	user = request.user
	title = drive.clean_name(b["name"])
	on_conflict = b.get("on_conflict")
	target = None
	if b.get("node_id"):
		target = drive.require(b["node_id"], user, "editor")
		if target.kind != "file" or target.trashed:
			raise ApiError(409, "not_a_file", "Only a file in place can get a new version")
		if b.get("base_version") is not None and cint(b["base_version"]) != cint(target.content_version):
			raise ApiError(
				412, "version_conflict", "The file changed in the meantime", current=drive.view(target, user)
			)
		parent = drive.node(target.parent_node)
	else:
		if not b.get("parent_id"):
			raise ApiError(
				400,
				"validation_error",
				"Invalid request",
				errors=[{"field": "parent_id", "message": "is required"}],
			)
		parent = drive.require(b["parent_id"], user, "editor")
		drive._live_folder(parent)
		existing = drive._taken(parent.name, drive.name_key(title))
		if existing and on_conflict not in ("rename", "version"):
			raise drive._conflict(parent.name, title)
		if existing and on_conflict == "version" and drive.node(existing).kind != "file":
			raise drive._conflict(parent.name, title)
	times = drive.file_times(b.get("modified_at"), b.get("created_at"))
	source = drive.clean_source(b.get("source"))
	device, epoch = _device_epoch()
	content_type = clean_content_type(b.get("content_type"))
	return begin_upload(
		user,
		parent,
		target,
		title,
		on_conflict,
		b["size"],
		content_type,
		b.get("sha256"),
		times,
		source,
		device,
		epoch,
	)


def begin_upload(
	user, parent, target, title, on_conflict, size, content_type, sha256, times, source, device, epoch
):
	"""A transfer ticket for a file into `parent` (or a new version of `target`), or the file at once when Cloudy
	already holds these bytes."""
	from cloudy_core.api.storage import UPLOADS_PATH
	from cloudy_core.storage import engine

	result = engine.create_upload(user, device, epoch, "drive", title, size, content_type, sha256)
	if result.get("deduplicated"):
		ref = frappe.db.get_value(
			"Cloudy Object Ref", result["ref"]["id"], ["name", "blob", "size", "content_type"], as_dict=True
		)
		node_id = drive.attach(
			user,
			parent.owner_user,
			parent.name,
			target.name if target else None,
			title,
			ref,
			on_conflict or "rename",
			times,
			source,
		)
		if not target:  # a scanned PDF already stored once still gets its name suggestion (D-174)
			from cloudy_drive import scannames

			scannames.on_file_added(node_id, source)
		return ApiResponse({"status": "completed", "node": drive.view(drive.node(node_id), user)}, 200)
	frappe.get_doc(
		{
			"doctype": "Drive Upload",
			"name": result["upload_id"],
			"user": user,
			"space_user": parent.owner_user,
			"parent_node": parent.name,
			"target_node": target.name if target else None,
			"title": title,
			"on_conflict": on_conflict or "rename",
			"source": source,
			**times,
		}
	).insert(ignore_permissions=True)
	return ApiResponse(
		{
			"status": "ticketed",
			"upload_id": result["upload_id"],
			"ticket": result["ticket"],
			"expires_at": result["expires_at"],
			"endpoint": UPLOADS_PATH,
		},
		201,
	)


def upload_result(request: ApiRequest):
	up = frappe.db.get_value(
		"Drive Upload",
		{"name": request.params["upload_id"], "user": request.user},
		["result_node"],
		as_dict=True,
	)
	if not up:
		raise ApiError(404, "not_found", "Not found")
	state = frappe.db.get_value("Cloudy Upload Session", request.params["upload_id"], "state")
	n = drive.node(up.result_node) if up.result_node else None
	return {
		"state": state,
		"node": drive.view(n, request.user) if n and drive.role_on(n, request.user) else None,
	}


# --- sharing ---------------------------------------------------------------------------------------------


def recipients(request: ApiRequest):
	from cloudy_core import collab

	return collab.recipients("drive", request.user, request.query.get("q", ""))


def grants(request: ApiRequest):
	n = drive.require(request.params["id"], request.user, "owner")
	return {"grants": drive.list_grants(n)}


def add_grant(request: ApiRequest):
	b = request.body
	return {"grants": drive.share(request.user, request.params["id"], b["email"], b["role"])}


def remove_grant(request: ApiRequest):
	return {"grants": drive.unshare(request.user, request.params["id"], request.params["grant_id"])}


# --- scanned document names (D-174) ---


def scan_names(request: ApiRequest):
	from cloudy_drive import scannames

	return {"suggestions": scannames.pending(request.user, request.query.get("folder"))}


def scan_name_apply(request: ApiRequest):
	from cloudy_drive import scannames

	return scannames.apply(request.user, request.params["id"], (request.body or {}).get("name"))


def scan_name_dismiss(request: ApiRequest):
	from cloudy_drive import scannames

	scannames.dismiss(request.user, request.params["id"])
	return {}


def scan_name_undo(request: ApiRequest):
	from cloudy_drive import scannames

	return scannames.undo(request.user, request.params["id"])


def scan_naming_settings(request: ApiRequest):
	from cloudy_drive import scannames

	return scannames.prefs(request.user)


def scan_naming_save(request: ApiRequest):
	from cloudy_drive import scannames

	return scannames.save_prefs(request.user, request.body or {})


def _r(method, path, handler, summary, **kw):
	return Route(method, path, handler, app="drive", summary=summary, **kw)


PAGE = {
	"limit": {"type": "integer", "minimum": 1, "maximum": 500},
	"offset": {"type": "integer", "minimum": 0},
}
COLOR = {"type": "string", "enum": list(drive.FOLDER_COLORS)}
ROUTES = (
	Route("GET", "drive/status", status, app="drive", summary="Drive availability for this account"),
	_r(
		"GET",
		"drive/scan-names",
		scan_names,
		"Name suggestions for scanned documents, newest first (optionally in one folder)",
		query=obj({"folder": ID}),
	),
	_r(
		"POST",
		"drive/scan-names/{id}/apply",
		scan_name_apply,
		"Rename a scanned document to its suggestion, or to the given name (a free variant if taken)",
		body=obj({"name": NAME}),
		errors=("not_found", "no_suggestion", "invalid_name"),
	),
	_r(
		"POST",
		"drive/scan-names/{id}/dismiss",
		scan_name_dismiss,
		"Keep the current name",
		errors=("not_found",),
	),
	_r(
		"POST",
		"drive/scan-names/{id}/undo",
		scan_name_undo,
		"Back to the name before the suggestion was applied",
		errors=("not_found", "nothing_to_undo"),
	),
	_r("GET", "drive/scan-naming", scan_naming_settings, "Scanned document naming: mode and known people"),
	_r(
		"PUT",
		"drive/scan-naming",
		scan_naming_save,
		"Change the naming mode (off, suggest, auto) or the people names may contain",
		body=obj(
			{
				"mode": {"type": "string", "enum": ["off", "suggest", "auto"]},
				"known_people": {"type": "array", "maxItems": 20, "items": string(0, 80)},
			}
		),
	),
	_r("GET", "drive/root", root, "The caller's top folder (My Drive)"),
	_r("GET", "drive/nodes/{id}", get_node, "One item with its breadcrumbs", errors=("not_found",)),
	_r(
		"GET",
		"drive/nodes/{id}/children",
		list_children,
		"Folder contents (folders first)",
		query=obj(
			{
				"sort": {"type": "string", "enum": ["name", "updated", "size", "modified"]},
				"order": {"type": "string", "enum": ["asc", "desc"]},
				**PAGE,
			}
		),
	),
	_r("GET", "drive/search", search, "Find items by name", query=obj({"q": string(1, 100)}, ("q",))),
	_r("GET", "drive/recent", recent, "Recently changed files"),
	_r("GET", "drive/favorites", favorites, "Starred items"),
	_r("GET", "drive/shared", shared, "Items shared with the caller"),
	_r("GET", "drive/trash", trash_list, "Items in the caller's trash"),
	_r("POST", "drive/trash/empty", empty_trash, "Delete everything in the trash for good"),
	_r("GET", "drive/usage", usage, "Storage used by the caller"),
	_r("GET", "drive/large-files", large_files, "The caller's largest files, largest first (with locations)"),
	_r("GET", "drive/counts", counts, "Item counts for the navigation (My Drive, starred, trash)"),
	_r(
		"GET",
		"drive/changes",
		changes,
		"Change journal after a cursor (sync clients)",
		query=obj(
			{
				"cursor": {"type": "integer", "minimum": 0},
				"limit": {"type": "integer", "minimum": 1, "maximum": 500},
			}
		),
		errors=("cursor_expired",),
	),
	_r("GET", "drive/changes/latest", changes_latest, "The newest change cursor"),
	_r(
		"POST",
		"drive/folders",
		create_folder,
		"Create a folder (idempotent with client_op_id)",
		body=obj(
			{"parent_id": ID, "name": NAME, "client_op_id": string(1, 64), "color": COLOR},
			("parent_id", "name"),
		),
		status=201,
		errors=("name_conflict", "invalid_name", "not_found"),
	),
	_r(
		"PATCH",
		"drive/nodes/{id}",
		update_node,
		"Rename, move or recolour (version = metadata_version for a conditional change)",
		body=obj(
			{"name": NAME, "parent_id": ID, "version": {"type": "integer", "minimum": 0}, "color": COLOR}
		),
		errors=("name_conflict", "version_conflict", "cross_space_move", "move_into_itself"),
	),
	_r("POST", "drive/nodes/{id}/trash", trash_node, "Move to the trash (with everything inside)"),
	_r("POST", "drive/nodes/{id}/restore", restore_node, "Restore from the trash", errors=("not_in_trash",)),
	_r("DELETE", "drive/nodes/{id}", delete_node, "Delete a trashed item for good (owner)", status=204),
	_r(
		"POST",
		"drive/nodes/{id}/copy",
		copy_node,
		"Copy into a folder (no bytes are copied)",
		body=obj({"parent_id": ID, "name": NAME}, ("parent_id",)),
		status=201,
	),
	_r("PUT", "drive/nodes/{id}/favorite", favorite, "Star", status=204),
	_r("DELETE", "drive/nodes/{id}/favorite", favorite, "Unstar", status=204),
	_r(
		"POST",
		"drive/nodes/{id}/download",
		download,
		"A signed download link (inline for media and PDF unless attachment)",
		body=obj({"attachment": BOOLEAN, "version_id": ID}),
	),
	_r(
		"POST",
		"drive/archive",
		archive,
		"A signed ZIP download of files and folders (folders with everything below them)",
		body=obj({"ids": {"type": "array", "items": ID, "maxItems": 500}}, ("ids",)),
	),
	_r(
		"GET",
		"drive/nodes/{id}/content",
		content,
		"Redirect to the current content",
		status=302,
		query=obj({"attachment": string(1, 1)}),
	),
	_r("GET", "drive/nodes/{id}/versions", versions, "Version history"),
	_r("GET", "drive/nodes/{id}/activity", activity, "What happened to an item, newest first"),
	_r(
		"POST",
		"drive/nodes/{id}/versions/{version_id}/restore",
		restore_version,
		"Make an old version current",
	),
	_r(
		"POST",
		"drive/uploads",
		start_upload,
		"Upload into a folder (or a new version of node_id); returns a transfer ticket",
		body=obj(
			{
				"parent_id": ID,
				"node_id": ID,
				"base_version": {"type": "integer", "minimum": 0},
				"name": NAME,
				"size": {"type": "integer", "minimum": 0},
				"content_type": string(0, 127),
				"sha256": SHA256,
				"on_conflict": {"type": "string", "enum": ["rename", "version"]},
				# Feature drive.client_times_v1 (D-176): the file's own times, kept apart from updated_at.
				"modified_at": DATETIME,
				"created_at": DATETIME,
				# Feature drive.upload_source_v1 (D-174): what produced the file.
				"source": UPLOAD_SOURCE,
			},
			("name", "size"),
		),
		status=201,
		errors=("name_conflict", "quota_exceeded", "file_too_large", "storage_unavailable"),
	),
	_r("GET", "drive/uploads/{upload_id}", upload_result, "Where a finished upload landed"),
	_r(
		"GET",
		"drive/recipients",
		recipients,
		"Accounts of this server with Drive that an item can be shared with (the caller left out)",
		query=obj({"q": string(0, 100)}),
	),
	_r("GET", "drive/nodes/{id}/grants", grants, "Who the item is shared with (owner)"),
	_r(
		"POST",
		"drive/nodes/{id}/grants",
		add_grant,
		"Share with another Cloudy account",
		body=obj(
			{
				"email": {"type": "string", "format": "email", "maxLength": 140},
				"role": {"type": "string", "enum": ["viewer", "editor"]},
			},
			("email", "role"),
		),
		errors=("recipient_not_found", "share_with_self"),
	),
	_r("DELETE", "drive/nodes/{id}/grants/{grant_id}", remove_grant, "Stop sharing with one account"),
)
