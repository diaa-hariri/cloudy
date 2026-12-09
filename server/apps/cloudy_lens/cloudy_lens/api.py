"""Lens API routes (all require Lens access; ownership checks are in cloudy_lens.lens)."""

from __future__ import annotations

import frappe
from cloudy_core.api.router import ApiError, ApiRequest, ApiResponse, Route
from cloudy_core.api.schema import BOOLEAN, obj, string
from cloudy_core.storage import status as storage_status

from cloudy_lens import lens

ID = {"type": "string", "pattern": r"[0-9a-f-]{36}", "minLength": 36, "maxLength": 36}
IDS = {"type": "array", "items": ID, "minItems": 1, "maxItems": 500}
SHA256 = {"type": "string", "pattern": r"[0-9a-f]{64}", "minLength": 64, "maxLength": 64}
DATETIME = string(10, 40)
_GROUP_IDS = {"type": "array", "items": ID, "maxItems": 200}
_DAY = {"type": "string", "pattern": r"^\d{4}-\d{2}-\d{2}$"}
_FLAG = {"type": "string", "enum": ["1", "true"]}
# The search filter contract (cloudy_lens/discover.py): the same for the search page, the search panel,
# place and person galleries and the native apps.
SEARCH_QUERY = obj(
	{
		"q": string(1, 300),
		"mode": {
			"type": "string",
			"enum": ["context", "smart", "filename", "description", "path", "ocr", "metadata"],
		},
		"offset": {"type": "string", "pattern": r"^\d{1,6}$"},
		"sort": {"type": "string", "enum": ["relevance", "newest", "oldest", "added"]},
		"people": {"type": "string", "pattern": r"^[0-9a-f-]{36}(,[0-9a-f-]{36}){0,19}$"},
		"people_match": {"type": "string", "enum": ["any", "all"]},
		"person": {"type": "string", "pattern": r"^[0-9a-f-]{36}$"},
		"country": {"type": "string", "pattern": r"^([A-Z]{2}|-)$"},
		"region": string(1, 140),
		"city": string(1, 140),
		"place": string(1, 140),
		"location": {"type": "string", "enum": ["with", "without"]},
		"bbox": {"type": "string", "pattern": r"^-?\d{1,3}(\.\d+)?(,-?\d{1,3}(\.\d+)?){3}$", "maxLength": 80},
		"from": _DAY,
		"to": _DAY,
		"added_from": _DAY,
		"added_to": _DAY,
		"kind": {"type": "string", "enum": ["photo", "video", "live"]},
		"make": string(1, 120),
		"model": string(1, 120),
		"lens": string(1, 120),
		"favorite": _FLAG,
		"archive": {"type": "string", "enum": ["exclude", "include", "only"]},
		"archived": _FLAG,
		"album": {"type": "string", "pattern": r"^[0-9a-f-]{36}$"},
		"no_album": _FLAG,
	}
)
SCOPE = obj({"view": {"type": "string", "enum": list(lens.VIEWS)}, "album": ID, "person": ID})


def archive(request: ApiRequest):
	from cloudy_core.storage import archive as zip_archive

	b = request.body or {}
	title, entries = lens.archive_entries(request.user, b.get("ids") or [], b.get("album"))
	return zip_archive.issue(request.user, title, entries)


def status(_request: ApiRequest):
	storage = storage_status()
	return {
		"app": "lens",
		"ready": storage["ready"],
		"blocked_by": None if storage["ready"] else "storage",
		"storage_ready": storage["ready"],
	}


def _ctx():
	from cloudy_core.api.storage import _device_epoch

	return _device_epoch()


def _views(rows, user):
	return lens.views(rows, user)


# --- timeline --------------------------------------------------------------------------------------------


def _scope_of(request: ApiRequest) -> tuple[str, str | None]:
	"""The view and its subject (an album, a person or a partnership). `lens._scope` checks the locked
	folder's unlock and resolves a partnership to its library owner itself."""
	q = request.query
	return q.get("view", "timeline"), q.get("album") or q.get("person")


def timeline(request: ApiRequest):
	view, subject = _scope_of(request)
	return {"buckets": lens.buckets(view, request.user, subject)}


def timeline_month(request: ApiRequest):
	import re

	if not re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", request.params["month"]):
		raise ApiError(404, "not_found", "Not found")
	view, subject = _scope_of(request)
	rows = lens.month_assets(view, request.user, request.params["month"], subject)
	return {"month": request.params["month"], "items": _views(rows, request.user)}


# --- locked folder and partner sharing (locked.py, partners.py) ------------------------------------------


def locked_status(request: ApiRequest):
	from cloudy_lens import locked

	return locked.status(request.user)


def locked_pin(request: ApiRequest):
	from cloudy_lens import locked

	b = request.body
	return locked.set_pin(request.user, b["pin"], b["password"])


def locked_unlock(request: ApiRequest):
	from cloudy_lens import locked

	return locked.unlock(request.user, request.body["pin"])


def locked_lock(request: ApiRequest):
	from cloudy_lens import locked

	return locked.lock(request.user)


def locked_move(request: ApiRequest):
	from cloudy_lens import locked

	b = request.body
	return {"changed": locked.move(request.user, b["ids"], bool(b["locked"]))}


def locked_delete(request: ApiRequest):
	from cloudy_lens import locked

	return {"deleted": locked.delete(request.user, request.body["ids"])}


def lens_links(request: ApiRequest):
	from cloudy_lens import links

	return {"links": links.owner_links(request.user)}


def partner_list(request: ApiRequest):
	from cloudy_lens import partners

	return partners.listing(request.user)


def partner_add(request: ApiRequest):
	from cloudy_lens import partners

	return partners.add(request.user, request.body["email"])


def partner_remove(request: ApiRequest):
	from cloudy_lens import partners

	return partners.remove(request.user, request.params["id"])


def partner_get(request: ApiRequest):
	"""One library shared with the caller: whose it is (for the page title)."""
	from cloudy_lens import partners

	owner = partners.resolve(request.user, request.params["id"])
	return {"id": request.params["id"], "email": owner, "name": partners.display_name(owner)}


# --- assets ----------------------------------------------------------------------------------------------


def get_asset(request: ApiRequest):
	return lens.detail(lens.readable_asset(request.params["id"], request.user), request.user)


def update_asset(request: ApiRequest):
	b, user, asset_id = request.body, request.user, request.params["id"]
	lens.asset(asset_id, user, lock=True)
	for field, on, off in (("favorite", "favorite", "unfavorite"), ("archived", "archive", "unarchive")):
		if field in b:
			lens.apply(user, [asset_id], on if b[field] else off)
	if "taken_at" in b:
		lens.set_taken_at(user, asset_id, b["taken_at"])
	if "description" in b:
		text = (b["description"] or "").replace("\r", "").strip()[:2000]
		frappe.db.set_value("Lens Asset", asset_id, "description", text or None)
		_discover().changed(user)
	return get_asset(request)


def original(request: ApiRequest):
	"""302 to a fresh link to the original file (inline for playback, or ?download=1)."""
	from cloudy_core.api.storage import download_link

	a = lens.readable_asset(request.params["id"], request.user)
	ref = frappe.db.get_value(
		"Cloudy Object Ref", a.ref, ["name", "blob", "filename", "content_type"], as_dict=True
	)
	if not ref:
		raise ApiError(404, "not_found", "Not found")
	link = download_link(request.user, ref, request.query.get("download") == "1", filename=a.filename)
	return ApiResponse(None, 302, {"Location": link["url"], "Cache-Control": "no-store"})


def original_link(request: ApiRequest):
	"""The signed link `original` redirects to, as JSON: native apps read it rather than follow a redirect
	with their bearer token (same rules: readable asset, fresh short-lived link)."""
	from cloudy_core.api.storage import download_link

	a = lens.readable_asset(request.params["id"], request.user)
	ref = frappe.db.get_value(
		"Cloudy Object Ref", a.ref, ["name", "blob", "filename", "content_type"], as_dict=True
	)
	if not ref:
		raise ApiError(404, "not_found", "Not found")
	return download_link(request.user, ref, bool((request.body or {}).get("attachment")), filename=a.filename)


def bulk(request: ApiRequest):
	b = request.body
	return {"changed": lens.apply(request.user, b["ids"], b["action"])}


def empty_trash(request: ApiRequest):
	return {"deleted": lens.empty_trash(request.user)}


def _dupes():
	from cloudy_lens import dupes

	return dupes


def duplicates(request: ApiRequest):
	return _dupes().overview(request.user, request.query.get("level", "duplicate"))


def duplicate_get(request: ApiRequest):
	return _dupes().detail(request.user, request.params["id"])


def duplicate_preview(request: ApiRequest):
	b = request.body
	return _dupes().preview(request.user, request.params["id"], b["keep"], b["trash"], b.get("location_from"))


def duplicate_resolve(request: ApiRequest):
	b = request.body
	return _dupes().resolve(
		request.user,
		request.params["id"],
		b["keep"],
		b["trash"],
		merge=b.get("merge", True),
		stack=b.get("stack", False),
		location_from=b.get("location_from"),
		trash_all=b.get("trash_all", False),
	)


def duplicate_state(request: ApiRequest):
	return _dupes().set_state(request.user, request.params["id"], request.body["state"])


def duplicates_bulk(request: ApiRequest):
	b = request.body
	return _dupes().resolve_many(request.user, b["ids"], b["mode"])


def duplicates_undo(request: ApiRequest):
	return _dupes().undo_any(request.user, request.body["token"])


def admin_duplicates(_request: ApiRequest):
	return _dupes().admin_overview()


def admin_duplicates_settings(request: ApiRequest):
	_dupes().save_settings(request.body or {})
	return _dupes().admin_overview()


def admin_duplicates_action(request: ApiRequest):
	return _dupes().admin_action(request.params["action"])


# --- stacks and library utilities --------------------------------------------------------------------------


def _stacks():
	from cloudy_lens import stacks

	return stacks


def stack_create(request: ApiRequest):
	b = request.body
	return ApiResponse(_stacks().create(request.user, b["ids"], b.get("cover")), 201)


def stack_get(request: ApiRequest):
	return _stacks().get(request.user, request.params["id"])


def stack_update(request: ApiRequest):
	return _stacks().set_cover(request.user, request.params["id"], request.body["cover"])


def stack_remove(request: ApiRequest):
	return {"stack": _stacks().remove(request.user, request.params["id"], request.body["ids"])}


def stack_delete(request: ApiRequest):
	return {"unstacked": _stacks().unstack(request.user, request.params["id"])}


def utilities(request: ApiRequest):
	return lens.utilities(request.user)


def counts(request: ApiRequest):
	return lens.counts(request.user)


def large_files(request: ApiRequest):
	q = request.query
	return lens.large_files(request.user, q.get("kind"), int(q.get("offset") or 0))


# --- uploads ---------------------------------------------------------------------------------------------


def start_upload(request: ApiRequest):
	"""Ask Core for a transfer ticket. Content the library already holds answers `duplicate` without a
	transfer; the asset appears when the last byte is committed (Core hook), even if the browser is gone."""
	from cloudy_core.api.storage import UPLOADS_PATH, clean_content_type
	from cloudy_core.storage import engine, media

	b, user = request.body, request.user
	content_type = clean_content_type(b.get("content_type"))
	if media.kind_of(content_type) not in ("image", "video"):
		raise ApiError(415, "unsupported_media", "Lens stores photos and videos", content_type=content_type)
	album = b.get("album")
	if album:
		lens.album_access(album, user, "contributor")
	device, epoch = _ctx()
	if b.get("sha256"):
		existing = frappe.db.get_value("Lens Asset", {"owner_user": user, "sha256": b["sha256"]}, "name")
		if existing:
			if album:
				lens.add_to_album(album, user, [existing])
			return ApiResponse(
				{"status": "duplicate", "asset": _views([lens.asset(existing, user)], user)[0]}, 200
			)
	taken_hint = None
	if b.get("taken_hint"):
		from cloudy_core.timeutil import to_system

		try:
			taken_hint = to_system(b["taken_hint"])
		except Exception:
			taken_hint = None  # only a hint; the file's own metadata wins anyway
	result = engine.create_upload(
		user, device, epoch, "lens", b["filename"], b["size"], content_type, b.get("sha256")
	)
	if result.get("deduplicated"):
		ref = frappe.db.get_value(
			"Cloudy Object Ref",
			result["ref"]["id"],
			["name", "blob", "size", "content_type", "filename"],
			as_dict=True,
		)
		asset_id, duplicate = lens.create_asset(user, ref, taken_hint, album)
		return ApiResponse(
			{
				"status": "duplicate" if duplicate else "completed",
				"asset": _views([lens.asset(asset_id, user)], user)[0],
			},
			200,
		)
	frappe.get_doc(
		{
			"doctype": "Lens Upload",
			"name": result["upload_id"],
			"user": user,
			"filename": b["filename"][:255],
			"taken_hint": taken_hint,
			"album": album,
			"folder": lens.clean_folder(b.get("folder")),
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
		"Lens Upload",
		{"name": request.params["upload_id"], "user": request.user},
		["result_asset", "duplicate"],
		as_dict=True,
	)
	if not up:
		raise ApiError(404, "not_found", "Not found")
	state = frappe.db.get_value("Cloudy Upload Session", request.params["upload_id"], "state")
	a = None
	if up.result_asset and frappe.db.exists(
		"Lens Asset", {"name": up.result_asset, "owner_user": request.user}
	):
		a = _views([lens.asset(up.result_asset, request.user)], request.user)[0]
	return {"state": state, "duplicate": bool(up.duplicate), "asset": a}


# --- albums ----------------------------------------------------------------------------------------------


def list_albums(request: ApiRequest):
	return {"albums": lens.albums(request.user)}


def _album_view(album_id: str, user: str):
	return next(a for a in lens.albums(user) if a["id"] == album_id)


def create_album(request: ApiRequest):
	b = request.body
	album_id = lens.create_album(request.user, b["title"], b.get("asset_ids") or [])
	return ApiResponse(_album_view(album_id, request.user), 201)


def get_album(request: ApiRequest):
	lens.album_access(request.params["id"], request.user)
	return _album_view(request.params["id"], request.user)


def update_album(request: ApiRequest):
	b = request.body
	lens.update_album(request.params["id"], request.user, b.get("title"), b.get("cover_asset"))
	return _album_view(request.params["id"], request.user)


def delete_album(request: ApiRequest):
	lens.delete_album(request.params["id"], request.user)
	return ApiResponse(None, 204)


def album_add(request: ApiRequest):
	return {"added": lens.add_to_album(request.params["id"], request.user, request.body["ids"])}


def album_remove(request: ApiRequest):
	return {"removed": lens.remove_from_album(request.params["id"], request.user, request.body["ids"])}


def album_shares(request: ApiRequest):
	return {"shares": lens.shares(request.params["id"], request.user)}


def album_share(request: ApiRequest):
	b = request.body
	lens.share(request.params["id"], request.user, b["email"], b.get("role") or "viewer")
	return {"shares": lens.shares(request.params["id"], request.user)}


def album_unshare(request: ApiRequest):
	lens.unshare(request.params["id"], request.user, request.body["email"])
	return ApiResponse(None, 204)


# --- search, places, memories ------------------------------------------------------------------------


def search(request: ApiRequest):
	q = dict(request.query)
	if q.get("bbox"):
		q["bbox"] = [float(x) for x in q["bbox"].split(",")]
		south, west, north, east = q["bbox"]
		if not (-90 <= south <= north <= 90 and -180 <= west <= 180 and -180 <= east <= 180):
			raise ApiError(
				400, "validation_error", "Invalid request", errors=[{"field": "bbox", "message": "invalid"}]
			)
	if q.get("mode") == "smart":  # earlier name of the context mode
		q["mode"] = "context"
	from cloudy_lens import discover

	return discover.search(request.user, q)


def _discover():
	from cloudy_lens import discover

	return discover


def search_options(request: ApiRequest):
	return _discover().options(request.user)


def explore(request: ApiRequest):
	return _discover().explore(request.user)


def places_directory(request: ApiRequest):
	return _discover().places_directory(request.user)


def recent(request: ApiRequest):
	return _discover().recent(request.user, request.query.get("before"))


def _ocr():
	from cloudy_lens import ocr

	return ocr


def admin_ocr(_request: ApiRequest):
	return _ocr().admin_overview()


def admin_ocr_settings(request: ApiRequest):
	_ocr().save_settings(request.body or {})
	return _ocr().admin_overview()


def admin_ocr_action(request: ApiRequest):
	return _ocr().admin_action(request.params["action"], request.body or {})


def _ocr_internal(path, fn, body, summary):
	return Route(
		"POST",
		"internal/lens/ocr/" + path,
		lambda r: _retrying(getattr(_ocr(), fn), r.body or {}),
		access="service",
		body=body,
		summary=summary,
	)


def places(request: ApiRequest):
	from cloudy_lens import geo

	return geo.points(request.user)


def place_collections(request: ApiRequest):
	from cloudy_lens import geo

	return geo.collections(request.user)


def asset_views(request: ApiRequest):
	from cloudy_lens import geo

	return {"items": geo.views_for(request.user, request.body["ids"])}


def place_search(request: ApiRequest):
	from cloudy_core.storage import places as gazetteer

	return {"places": gazetteer.search(request.query.get("q", ""))}


def place_cities(_request: ApiRequest):
	from cloudy_core.storage import places as gazetteer

	return {"cities": gazetteer.major()}


def set_location(request: ApiRequest):
	from cloudy_lens import geo

	b = request.body
	return {"changed": geo.set_location(request.user, b["ids"], b)}


# --- people -------------------------------------------------------------------------------------------------


def _faces():
	from cloudy_lens import faces

	return faces


def people(request: ApiRequest):
	return _faces().people(request.user)


def person_get(request: ApiRequest):
	return _faces().person(request.user, request.params["id"])


def person_update(request: ApiRequest):
	return _faces().update_person(request.user, request.params["id"], request.body or {})


def person_merge(request: ApiRequest):
	return _faces().merge(request.user, request.params["id"], request.body["ids"])


def person_not_same(request: ApiRequest):
	_faces().not_same(request.user, request.params["id"], request.body["other"])
	return ApiResponse(None, 204)


def person_faces(request: ApiRequest):
	q = request.query
	pid = request.params["id"]
	return _faces().person_faces(
		request.user, None if pid == "unassigned" else pid, offset=int(q.get("offset") or 0)
	)


def people_suggestions(request: ApiRequest):
	return {"suggestions": _faces().suggestions(request.user)}


def people_search(request: ApiRequest):
	return {"people": _faces().search_people(request.user, request.query.get("q", ""))}


def asset_faces(request: ApiRequest):
	lens.asset(request.params["id"], request.user)
	return {"faces": _faces().asset_faces(request.user, request.params["id"])}


def faces_assign(request: ApiRequest):
	b = request.body
	return _faces().assign(request.user, b["faces"], b.get("person"), b.get("name"))


def face_add(request: ApiRequest):
	b = request.body
	return _faces().add_face(request.user, request.params["id"], b["box"], b.get("person"), b.get("name"))


def faces_reject(request: ApiRequest):
	return _faces().reject(request.user, request.body["faces"])


def faces_undo(request: ApiRequest):
	return _faces().undo(request.user, request.body["token"])


def faces_rescan(request: ApiRequest):
	ids = request.body["ids"]
	owned = frappe.get_all(
		"Lens Asset", filters={"name": ["in", ids], "owner_user": request.user}, pluck="name"
	)
	return {"count": _faces().queue(user=request.user, ids=owned, missing_only=False) if owned else 0}


def _clip():
	from cloudy_lens import clip

	return clip


def search_warm(_request: ApiRequest):
	"""The search box got focus: load the text encoder so the first query does not wait for it."""
	return {"ready": _clip().warm()}


def admin_clip(_request: ApiRequest):
	return _clip().admin_overview()


def admin_clip_settings(request: ApiRequest):
	from cloudy_core import audit

	changed = _clip().save_settings(request.body or {})
	audit.record(
		"lens.clip_settings_changed", **{k: changed[k] for k in (request.body or {}) if k in changed}
	)
	return _clip().admin_overview()


def admin_clip_action(request: ApiRequest):
	from cloudy_core import audit

	result = _clip().admin_action(request.params["action"], request.body or {})
	audit.record("lens.clip_" + request.params["action"], count=result.get("count"))
	return result


def _clip_internal(path, fn, body, summary):
	return Route(
		"POST",
		"internal/lens/clip/" + path,
		lambda r: _retrying(getattr(_clip(), fn), r.body or {}),
		access="service",
		body=body,
		summary=summary,
	)


def admin_faces(_request: ApiRequest):
	return _faces().admin_overview()


def admin_faces_settings(request: ApiRequest):
	from cloudy_core import audit

	changed = _faces().save_settings(request.body or {})
	audit.record(
		"lens.faces_settings_changed", **{k: changed[k] for k in (request.body or {}) if k in changed}
	)
	return _faces().admin_overview()


def admin_faces_action(request: ApiRequest):
	from cloudy_core import audit

	result = _faces().admin_action(request.params["action"], request.body or {})
	audit.record("lens.faces_" + request.params["action"], count=result.get("count"))
	return result


def memories(request: ApiRequest):
	return {"memories": lens.memories(request.user)}


def _r(method, path, handler, summary, **kw):
	return Route(method, path, handler, app="lens", summary=summary, **kw)


# --- imports (service only: the import tool; the edge never routes internal/*) --------------------------


# --- library imports (administration) -----------------------------------------------------------------


def admin_imports(r: ApiRequest):
	from cloudy_lens import importer

	return importer.admin_overview()


def admin_import_start(r: ApiRequest):
	from cloudy_lens import importer

	return ApiResponse(importer.admin_start(r.user, r.body["snapshot"], r.body["user"]), 201)


def admin_import_control(r: ApiRequest):
	from cloudy_lens import importer

	return importer.admin_control(r.params["id"], r.params["action"])


def admin_import_errors(r: ApiRequest):
	from cloudy_lens import importer

	return {"errors": importer.admin_errors(r.params["id"])}


def _retrying(handler, body: dict):
	"""Worker reports touch the same asset rows (faces, smart search, media): when another transaction
	changed a row first (snapshot conflict or deadlock), start again once instead of failing the report."""
	try:
		return handler(body)
	except frappe.QueryDeadlockError:
		frappe.db.rollback()
		return handler(body)


def _faces_internal(path, fn, body, summary):
	return Route(
		"POST",
		"internal/lens/faces/" + path,
		lambda r: _retrying(getattr(_faces(), fn), r.body or {}),
		access="service",
		body=body,
		summary=summary,
	)


def _import(path, fn, body, summary):
	from cloudy_lens import importer

	handler = getattr(importer, fn)
	return Route(
		"POST",
		"internal/lens/import/" + path,
		lambda r: handler(r.body or {}),
		access="service",
		body=body,
		summary=summary,
	)


_SRC = string(4, 81)
UUID_FIELD = {"type": "string", "format": "uuid"}
_USER = string(3, 140)
_SHA = {"type": "string", "pattern": "^[0-9a-f]{64}$"}


_COUNTS = {"type": "object", "additionalProperties": {"type": "number"}}
_NAME = {"type": "string", "maxLength": 140, "nullable": True}
_SNAPSHOT = obj(
	{
		"id": string(1, 64),
		"account_name": _NAME,
		"account_email": _NAME,
		"items": {"type": "integer", "minimum": 0},
		"bytes": {"type": "integer", "minimum": 0},
		"albums": {"type": "integer", "minimum": 0},
		"live": {"type": "integer", "minimum": 0},
		"created_at": string(0, 40),
	},
	("id",),
)
_ERROR = obj(
	{"source": string(1, 81), "error": {"type": "string", "maxLength": 1000, "nullable": True}}, ("source",)
)
ROUTES = (
	Route("GET", "lens/status", status, app="lens", summary="Lens availability for this account"),
	Route(
		"GET",
		"admin/lens/imports",
		admin_imports,
		access="admin",
		summary="Library imports: snapshots and history",
	),
	Route(
		"POST",
		"admin/lens/imports",
		admin_import_start,
		access="admin",
		body=obj({"snapshot": string(1, 64), "user": _USER}, ("snapshot", "user")),
		summary="Start a library import into an account",
	),
	Route(
		"POST",
		"admin/lens/imports/{id}/{action}",
		admin_import_control,
		access="admin",
		summary="Pause, resume or cancel a library import (action: pause, resume, cancel)",
	),
	Route(
		"GET",
		"admin/lens/imports/{id}/errors",
		admin_import_errors,
		access="admin",
		summary="Items an import could not copy",
	),
	_import(
		"snapshots",
		"snapshots",
		obj({"snapshots": {"type": "array", "maxItems": 50, "items": _SNAPSHOT}}),
		"Importer: the snapshots it can read",
	),
	_import(
		"claim",
		"claim",
		obj({"snapshots": {"type": "array", "maxItems": 50, "items": string(1, 64)}}),
		"Importer: take the next import job among the snapshots it can read",
	),
	_import(
		"progress",
		"progress",
		obj(
			{
				"job": UUID_FIELD,
				"counters": _COUNTS,
				"errors": {"type": "array", "maxItems": 200, "items": _ERROR},
			},
			("job",),
		),
		"Importer: report progress; answers continue, pause or cancel",
	),
	_import(
		"finish",
		"finish",
		obj(
			{
				"job": UUID_FIELD,
				"state": string(1, 20),
				"counters": _COUNTS,
				"error": {"type": "string", "maxLength": 500, "nullable": True},
			},
			("job", "state"),
		),
		"Importer: a job ended",
	),
	_import(
		"start",
		"start",
		obj(
			{
				"user": _USER,
				"source": _SRC,
				"filename": string(1, 255),
				"size": {"type": "integer", "minimum": 0},
				"content_type": string(1, 100),
				"sha256": _SHA,
				"taken_hint": {"type": "string", "maxLength": 40, "nullable": True},
				"favorite": BOOLEAN,
				"archived": BOOLEAN,
				"hidden": BOOLEAN,
			},
			("user", "source", "filename", "size", "content_type", "sha256"),
		),
		"Import: state of one source item, or a transfer ticket",
	),
	_import(
		"result",
		"result",
		obj({"user": _USER, "upload_id": {"type": "string", "format": "uuid"}}, ("user", "upload_id")),
		"Import: asset of a finished upload",
	),
	_import(
		"link",
		"link",
		obj(
			{
				"user": _USER,
				"albums": {
					"type": "array",
					"maxItems": 2000,
					"items": obj(
						{
							"source": _SRC,
							"title": string(0, 140),
							"cover": {"type": "string", "maxLength": 81, "nullable": True},
							"assets": {"type": "array", "maxItems": 10000, "items": _SRC},
						},
						("source", "assets"),
					),
				},
				"live": {
					"type": "array",
					"maxItems": 100000,
					"items": obj({"photo": _SRC, "video": _SRC}, ("photo", "video")),
				},
			},
			("user",),
		),
		"Import: albums and Live Photo pairs",
	),
	_import(
		"verify",
		"verify",
		obj(
			{"user": _USER, "sources": {"type": "array", "maxItems": 1000, "items": _SRC}},
			("user", "sources"),
		),
		"Import: stored checksums per source item",
	),
	_r(
		"GET",
		"lens/timeline",
		timeline,
		"Months with asset counts, newest first (view: timeline, favorites, archive, trash, album)",
		query=SCOPE,
	),
	_r(
		"GET",
		"lens/timeline/{month}",
		timeline_month,
		"The assets of one month (YYYY-MM), newest first",
		query=SCOPE,
		errors=("not_found",),
	),
	_r("GET", "lens/assets/{id}", get_asset, "One asset with metadata and albums", errors=("not_found",)),
	_r(
		"PATCH",
		"lens/assets/{id}",
		update_asset,
		"Favorite, archive, describe, or correct the capture time",
		body=obj(
			{
				"favorite": BOOLEAN,
				"archived": BOOLEAN,
				"taken_at": DATETIME,
				"description": {"type": "string", "maxLength": 2000, "nullable": True},
			}
		),
		errors=("not_found",),
	),
	_r(
		"GET",
		"lens/assets/{id}/original",
		original,
		"302 to the original file",
		query=obj({"download": {"type": "string", "enum": ["1"]}}),
		status=302,
	),
	_r(
		"POST",
		"lens/assets/{id}/download",
		original_link,
		"A signed link to the original file (inline unless attachment), for apps that do not follow redirects",
		body=obj({"attachment": {"type": "boolean"}}),
		errors=("not_found",),
	),
	_r(
		"POST",
		"lens/archive",
		archive,
		"A signed ZIP download of an album or of selected photos and videos (Live Photos with their motion part)",
		body=obj({"ids": {"type": "array", "items": ID, "maxItems": 500}, "album": ID}),
	),
	_r(
		"POST",
		"lens/assets/bulk",
		bulk,
		"Favorite, archive, trash, restore or delete (from the trash) up to 500 assets",
		body=obj(
			{
				"ids": IDS,
				"action": {
					"type": "string",
					"enum": ["favorite", "unfavorite", "archive", "unarchive", "trash", "restore", "delete"],
				},
			},
			("ids", "action"),
		),
		errors=("not_found", "not_in_trash"),
	),
	_r("POST", "lens/trash/empty", empty_trash, "Delete everything in the trash for good"),
	_r(
		"GET",
		"lens/duplicates",
		duplicates,
		"Duplicate groups to review (level: duplicate or similar), with recommendations and progress",
		query=obj({"level": {"type": "string", "enum": ["duplicate", "similar"]}}),
	),
	_r(
		"GET",
		"lens/duplicates/{id}",
		duplicate_get,
		"One group: items with full metadata, similarity and the recommended copy",
		errors=("not_found",),
	),
	_r(
		"POST",
		"lens/duplicates/{id}/preview",
		duplicate_preview,
		"What a decision would do: items kept and trashed, storage freed, metadata merged, conflicts",
		body=obj(
			{"keep": _GROUP_IDS, "trash": _GROUP_IDS, "location_from": {**ID, "nullable": True}},
			("keep", "trash"),
		),
		errors=("not_found", "group_changed"),
	),
	_r(
		"POST",
		"lens/duplicates/{id}/resolve",
		duplicate_resolve,
		"Keep some items, move the others to the trash (completing the kept copy), optionally stack the kept ones",
		body=obj(
			{
				"keep": _GROUP_IDS,
				"trash": _GROUP_IDS,
				"merge": BOOLEAN,
				"stack": BOOLEAN,
				"location_from": {**ID, "nullable": True},
				"trash_all": BOOLEAN,
			},
			("keep", "trash"),
		),
		errors=("not_found", "group_changed", "keeps_nothing"),
	),
	_r(
		"POST",
		"lens/duplicates/{id}/state",
		duplicate_state,
		"Review later (skipped), back to review (open), or not duplicates (dismissed)",
		body=obj({"state": {"type": "string", "enum": ["skipped", "open", "dismissed"]}}, ("state",)),
		errors=("not_found", "group_changed"),
	),
	_r(
		"POST",
		"lens/duplicates/bulk",
		duplicates_bulk,
		"Review several groups at once: recommended copies, keep all, or not duplicates",
		body=obj(
			{
				"ids": {"type": "array", "items": ID, "minItems": 1, "maxItems": 200},
				"mode": {"type": "string", "enum": ["recommended", "keep_all", "dismiss"]},
			},
			("ids", "mode"),
		),
	),
	_r(
		"POST",
		"lens/duplicates/undo",
		duplicates_undo,
		"Undo a duplicate review (one group or a bulk review) within 15 minutes",
		body=obj({"token": {"type": "string", "pattern": "^[0-9a-f]{32}$"}}, ("token",)),
		errors=("not_found",),
	),
	Route(
		"GET",
		"admin/lens/duplicates",
		admin_duplicates,
		access="admin",
		summary="Duplicate detection: state and settings",
	),
	Route(
		"PATCH",
		"admin/lens/duplicates",
		admin_duplicates_settings,
		access="admin",
		body=obj(
			{
				"enabled": BOOLEAN,
				"identical_pixels": {"type": "number"},
				"near_pixels": {"type": "number"},
				"copy_distance": {"type": "number"},
				"edit_distance": {"type": "number"},
				"similar_distance": {"type": "number"},
				"similar_seconds": {"type": "integer"},
			}
		),
		summary="Duplicate detection thresholds (changes examine every item again; reviews stay)",
	),
	Route(
		"POST",
		"admin/lens/duplicates/{action}",
		admin_duplicates_action,
		access="admin",
		summary="Duplicate detection: examine every item again (action: detect)",
	),
	_r(
		"POST",
		"lens/stacks",
		stack_create,
		"Stack the caller's items under a cover (stacks they are in are merged)",
		body=obj({"ids": {**IDS, "minItems": 2}, "cover": {**ID, "nullable": True}}, ("ids",)),
		errors=("not_found",),
	),
	_r("GET", "lens/stacks/{id}", stack_get, "A stack and its items, cover first", errors=("not_found",)),
	_r(
		"PATCH",
		"lens/stacks/{id}",
		stack_update,
		"Choose the cover of a stack",
		body=obj({"cover": ID}, ("cover",)),
		errors=("not_found",),
	),
	_r(
		"POST",
		"lens/stacks/{id}/remove",
		stack_remove,
		"Take items out of a stack (a stack of one item dissolves)",
		body=obj({"ids": IDS}, ("ids",)),
		errors=("not_found",),
	),
	_r(
		"DELETE",
		"lens/stacks/{id}",
		stack_delete,
		"Unstack: every item returns to the timeline",
		errors=("not_found",),
	),
	_r(
		"GET",
		"lens/utilities",
		utilities,
		"Library utilities: groups to review, storage, locations, processing",
	),
	_r("GET", "lens/counts", counts, "Item counts for the navigation (photos, people, albums, favourites…)"),
	_r(
		"GET",
		"lens/large-files",
		large_files,
		"The caller's largest photos and videos (with Live Photo motion parts counted), largest first",
		query=obj(
			{
				"kind": {"type": "string", "enum": ["photo", "video"]},
				"offset": {"type": "integer", "minimum": 0},
			}
		),
	),
	_r(
		"POST",
		"lens/uploads",
		start_upload,
		"Upload a photo or video; returns a transfer ticket, or the existing asset for content already in the library",
		body=obj(
			{
				"filename": string(1, 255),
				"size": {"type": "integer", "minimum": 1},
				"content_type": string(0, 127),
				"sha256": SHA256,
				"taken_hint": DATETIME,
				"album": ID,
				"folder": {"type": "string", "maxLength": 255},
			},
			("filename", "size", "content_type"),
		),
		status=201,
		errors=("unsupported_media", "quota_exceeded", "file_too_large", "storage_unavailable"),
	),
	_r(
		"GET",
		"lens/uploads/{upload_id}",
		upload_result,
		"The asset a finished upload became",
		errors=("not_found",),
	),
	_r("GET", "lens/albums", list_albums, "The caller's albums, recently changed first"),
	_r(
		"POST",
		"lens/albums",
		create_album,
		"Create an album (optionally with assets)",
		body=obj({"title": string(1, 120), "asset_ids": {**IDS, "minItems": 0}}, ("title",)),
		status=201,
	),
	_r("GET", "lens/albums/{id}", get_album, "One album", errors=("not_found",)),
	_r(
		"PATCH",
		"lens/albums/{id}",
		update_album,
		"Rename an album or choose its cover",
		body=obj({"title": string(1, 120), "cover_asset": ID}),
		errors=("not_found", "not_in_album"),
	),
	_r(
		"DELETE",
		"lens/albums/{id}",
		delete_album,
		"Delete an album (its photos stay in the library)",
		status=204,
	),
	_r(
		"POST",
		"lens/albums/{id}/assets",
		album_add,
		"Add assets to an album",
		body=obj({"ids": IDS}, ("ids",)),
		errors=("album_full",),
	),
	_r("GET", "lens/locked", locked_status, "Locked folder: set up, unlocked in this session, item count"),
	_r(
		"PUT",
		"lens/locked/pin",
		locked_pin,
		"Set or change the locked folder's PIN (4 to 6 digits); the account password confirms it",
		body=obj(
			{"pin": {"type": "string", "pattern": r"^\d{4,6}$"}, "password": string(1, 512)},
			("pin", "password"),
		),
		errors=("password_incorrect", "rate_limited"),
	),
	_r(
		"POST",
		"lens/locked/unlock",
		locked_unlock,
		"Unlock the locked folder for this session with the PIN",
		body=obj({"pin": {"type": "string", "pattern": r"^\d{4,6}$"}}, ("pin",)),
		errors=("pin_incorrect", "rate_limited", "locked_folder_not_set_up"),
	),
	_r("POST", "lens/locked/lock", locked_lock, "Lock the locked folder again in this session"),
	_r(
		"POST",
		"lens/locked/move",
		locked_move,
		"Move photos and videos into the locked folder, or back to the library (needs the folder unlocked)",
		body=obj({"ids": IDS, "locked": BOOLEAN}, ("ids", "locked")),
		errors=("locked_folder_not_set_up", "locked_folder_locked", "not_found"),
	),
	_r(
		"POST",
		"lens/locked/delete",
		locked_delete,
		"Delete items of the locked folder forever (they do not pass through the trash)",
		body=obj({"ids": IDS}, ("ids",)),
		errors=("locked_folder_locked", "not_found"),
	),
	_r("GET", "lens/links", lens_links, "My share links to Lens photos and albums, with thumbnails"),
	_r("GET", "lens/partners", partner_list, "Partner sharing: who sees my library, whose libraries I see"),
	_r(
		"POST",
		"lens/partners",
		partner_add,
		"Share my whole library (its timeline) with another Cloudy account that has Lens",
		body=obj({"email": string(3, 140)}, ("email",)),
		errors=("recipient_not_found", "share_self"),
	),
	_r("GET", "lens/partners/{id}", partner_get, "A library shared with me", errors=("not_found",)),
	_r(
		"DELETE",
		"lens/partners/{id}",
		partner_remove,
		"Stop sharing my library (owner), or stop seeing a shared library (partner)",
		errors=("not_found",),
	),
	_r("GET", "lens/albums/{id}/shares", album_shares, "People an album is shared with (owner only)"),
	_r(
		"POST",
		"lens/albums/{id}/shares",
		album_share,
		"Share an album with a Cloudy account (viewer or contributor), or change the role",
		body=obj(
			{"email": string(3, 140), "role": {"type": "string", "enum": ["viewer", "contributor"]}},
			("email",),
		),
		errors=("recipient_not_found", "share_self"),
	),
	_r(
		"POST",
		"lens/albums/{id}/shares/remove",
		album_unshare,
		"Stop sharing an album with someone (owners), or leave a shared album (recipients)",
		body=obj({"email": string(3, 140)}, ("email",)),
		status=204,
	),
	_r(
		"GET",
		"lens/search",
		search,
		"Search the library: by what photos show (context), file name, description, folder, text in the picture (ocr) or details (metadata), with combinable filters",
		query=SEARCH_QUERY,
	),
	_r(
		"GET",
		"lens/search/options",
		search_options,
		"What the search filters can offer, from the caller's library",
	),
	_r("GET", "lens/explore", explore, "Explore: named people, places with covers, recently added items"),
	_r(
		"GET",
		"lens/places/directory",
		places_directory,
		"Every place of the library (country, region, name) with a cover",
	),
	_r(
		"GET",
		"lens/recent",
		recent,
		"Recently added: items by the date they came into Cloudy, newest first",
		query=obj(
			{
				"before": {
					"type": "string",
					"pattern": r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}(\.\d+)?\|[0-9a-f-]{36}$",
				}
			}
		),
	),
	Route(
		"GET", "admin/lens/ocr", admin_ocr, access="admin", summary="Text recognition: state, model, worker"
	),
	Route(
		"PATCH",
		"admin/lens/ocr",
		admin_ocr_settings,
		access="admin",
		body=obj(
			{
				"enabled": BOOLEAN,
				"paused": BOOLEAN,
				"arabic": BOOLEAN,
				"min_score": {"type": "number"},
				"batch": {"type": "integer"},
				"threads": {"type": "integer"},
				"idle_unload": {"type": "integer"},
			}
		),
		summary="Text recognition settings",
	),
	Route(
		"POST",
		"admin/lens/ocr/{action}",
		admin_ocr_action,
		access="admin",
		body=obj({"user": {"type": "string", "maxLength": 140, "nullable": True}}),
		summary="Text recognition: retry, scan or reprocess (action)",
	),
	_ocr_internal(
		"claim",
		"claim",
		obj(
			{
				"worker": string(0, 64),
				"contract": {"type": "integer", "minimum": 0},
				"tasks": {"type": "array", "items": string(1, 16), "maxItems": 16},
				"stats": {"type": "object", "additionalProperties": True},
			}
		),
		"OCR worker: lease photos to read",
	),
	_ocr_internal(
		"report",
		"report",
		obj(
			{
				"results": {
					"type": "array",
					"maxItems": 32,
					"items": obj(
						{
							"asset": UUID_FIELD,
							"lines": {
								"type": "array",
								"maxItems": 2000,
								"items": {"type": "object", "additionalProperties": True},
							},
							"error": {"type": "string", "maxLength": 500},
							"permanent": BOOLEAN,
						},
						("asset",),
					),
				}
			},
			("results",),
		),
		"OCR worker: the lines read in a batch of photos",
	),
	_r(
		"GET",
		"lens/places",
		places,
		"Located photos and videos for the map ([id, latitude, longitude, taken, place index, video]), place"
		" names and counts",
	),
	_r("GET", "lens/places/collections", place_collections, "Countries and places with counts and covers"),
	_r(
		"POST",
		"lens/assets/views",
		asset_views,
		"Some of the caller's assets by id, in that order (map pins and the map's gallery)",
		body=obj({"ids": {**IDS, "maxItems": 200}}, ("ids",)),
	),
	_r("GET", "lens/places/cities", place_cities, "Large cities for map labels (public GeoNames data)"),
	_r(
		"GET",
		"lens/places/search",
		place_search,
		"Offline location search (GeoNames places, largest first)",
		query=obj({"q": string(1, 100)}),
	),
	_r(
		"POST",
		"lens/assets/location",
		set_location,
		"Correct, hide or restore the location of assets in Cloudy (files are never changed)",
		body=obj(
			{
				"ids": IDS,
				"mode": {"type": "string", "enum": ["set", "remove", "reset"]},
				"latitude": {"type": "number", "minimum": -90, "maximum": 90, "nullable": True},
				"longitude": {"type": "number", "minimum": -180, "maximum": 180, "nullable": True},
				"place": {"type": "integer", "minimum": 1, "nullable": True},
			},
			("ids", "mode"),
		),
	),
	_r(
		"GET",
		"lens/people",
		people,
		"People recognised in the library, with counts and representative faces",
	),
	_r("GET", "lens/people/suggestions", people_suggestions, "People who are probably the same person"),
	_r(
		"GET",
		"lens/people/search",
		people_search,
		"People whose name contains the text",
		query=obj({"q": string(1, 100)}),
	),
	_r("GET", "lens/people/{id}", person_get, "A person"),
	_r(
		"PATCH",
		"lens/people/{id}",
		person_update,
		"Name, hide, favourite or choose the representative face of a person",
		body=obj(
			{
				"name": {"type": "string", "maxLength": 120, "nullable": True},
				"hidden": BOOLEAN,
				"favorite": BOOLEAN,
				"birth_date": {"type": "string", "pattern": r"^\d{4}-\d{2}-\d{2}$", "nullable": True},
				"cover_face": {**ID, "nullable": True},
			}
		),
	),
	_r(
		"POST",
		"lens/people/{id}/merge",
		person_merge,
		"Merge people into this one (their faces move here)",
		body=obj({"ids": {**IDS, "maxItems": 50}}, ("ids",)),
	),
	_r(
		"POST",
		"lens/people/{id}/not-same",
		person_not_same,
		"Dismiss a merge suggestion",
		body=obj({"other": ID}, ("other",)),
		status=204,
	),
	_r(
		"GET",
		"lens/people/{id}/faces",
		person_faces,
		"A person's faces (or `unassigned`), for review and correction",
		query=obj({"offset": {"type": "string", "pattern": r"^\d{1,6}$"}}),
	),
	_r(
		"GET", "lens/assets/{id}/faces", asset_faces, "Faces in one of the caller's photos, with their people"
	),
	_r(
		"POST",
		"lens/assets/{id}/faces",
		face_add,
		"Add a face the detector missed (box relative to the photo), optionally for a person or a new person",
		body=obj(
			{
				"box": {"type": "array", "items": {"type": "number"}, "minItems": 4, "maxItems": 4},
				"person": {**ID, "nullable": True},
				"name": {"type": "string", "maxLength": 120, "nullable": True},
			},
			("box",),
		),
	),
	_r(
		"POST",
		"lens/faces/reject",
		faces_reject,
		"Not a face: hide detections from People (kept hidden through rescans)",
		body=obj({"faces": {**IDS, "maxItems": 300}}, ("faces",)),
	),
	_r(
		"POST",
		"lens/faces/undo",
		faces_undo,
		"Undo a face change (assignment, drawn face, not a face) within 15 minutes",
		body=obj({"token": {"type": "string", "pattern": "^[0-9a-f]{32}$"}}, ("token",)),
	),
	_r(
		"POST",
		"lens/faces/assign",
		faces_assign,
		"Move faces to a person, to a new named person, or off any person",
		body=obj(
			{
				"faces": {**IDS, "maxItems": 300},
				"person": {**ID, "nullable": True},
				"name": {"type": "string", "maxLength": 120, "nullable": True},
			},
			("faces",),
		),
	),
	_r(
		"POST",
		"lens/faces/rescan",
		faces_rescan,
		"Look for faces again in some of the caller's photos",
		body=obj({"ids": IDS}, ("ids",)),
	),
	_r("POST", "lens/search/warm", search_warm, "Prepare smart search (loads the text encoder)"),
	Route("GET", "admin/lens/clip", admin_clip, access="admin", summary="Smart search: state, model, worker"),
	Route(
		"PATCH",
		"admin/lens/clip",
		admin_clip_settings,
		access="admin",
		body=obj(
			{
				"enabled": BOOLEAN,
				"paused": BOOLEAN,
				"max_distance": {"type": "number"},
				"batch": {"type": "integer"},
				"threads": {"type": "integer"},
				"idle_unload": {"type": "integer"},
			}
		),
		summary="Smart search settings",
	),
	Route(
		"POST",
		"admin/lens/clip/{action}",
		admin_clip_action,
		access="admin",
		body=obj(
			{"user": {"type": "string", "maxLength": 140, "nullable": True}, "ids": {**IDS, "nullable": True}}
		),
		summary="Smart search: retry, scan, reprocess or reset (action)",
	),
	_clip_internal(
		"claim",
		"claim",
		obj(
			{
				"worker": string(0, 64),
				"contract": {"type": "integer", "minimum": 0},
				"tasks": {"type": "array", "items": string(1, 16), "maxItems": 16},
				"stats": {"type": "object", "additionalProperties": True},
			}
		),
		"Smart-search worker: lease assets to embed",
	),
	_clip_internal(
		"report",
		"report",
		obj(
			{
				"results": {
					"type": "array",
					"maxItems": 64,
					"items": obj(
						{
							"asset": UUID_FIELD,
							"embedding": {"type": "string", "maxLength": 4200},
							"signature": {"type": "string", "maxLength": 1400},
							"error": {"type": "string", "maxLength": 500},
							"permanent": BOOLEAN,
						},
						("asset",),
					),
				}
			},
			("results",),
		),
		"Smart-search worker: embeddings of a batch",
	),
	Route(
		"GET",
		"admin/lens/faces",
		admin_faces,
		access="admin",
		summary="Face recognition: state, model, worker",
	),
	Route(
		"PATCH",
		"admin/lens/faces",
		admin_faces_settings,
		access="admin",
		body=obj(
			{
				"enabled": BOOLEAN,
				"paused": BOOLEAN,
				"min_score": {"type": "number"},
				"max_distance": {"type": "number"},
				"min_faces": {"type": "integer"},
				"duplicate_distance": {"type": "number"},
				"batch": {"type": "integer"},
				"threads": {"type": "integer"},
				"idle_unload": {"type": "integer"},
			}
		),
		summary="Face recognition settings",
	),
	Route(
		"POST",
		"admin/lens/faces/{action}",
		admin_faces_action,
		access="admin",
		body=obj(
			{"user": {"type": "string", "maxLength": 140, "nullable": True}, "ids": {**IDS, "nullable": True}}
		),
		summary="Face recognition: retry, scan, reprocess, recognize or reset (action)",
	),
	_faces_internal(
		"claim",
		"claim",
		obj(
			{
				"worker": string(0, 64),
				"contract": {"type": "integer", "minimum": 0},
				"tasks": {"type": "array", "items": string(1, 16), "maxItems": 16},
				"stats": {"type": "object", "additionalProperties": True},
			}
		),
		"Face worker: lease assets to scan",
	),
	_faces_internal(
		"crop",
		"crop_report",
		obj(
			{
				"asset": UUID_FIELD,
				"faces": {
					"type": "array",
					"maxItems": 50,
					"items": obj(
						{
							"id": {"type": "string", "maxLength": 140},
							"thumb": {"type": "string", "maxLength": 16},
							"embedding": {"type": "string", "maxLength": 4096},
						},
						("id",),
					),
				},
			},
			("asset", "faces"),
		),
		"Face worker: thumbnails and embeddings of drawn faces",
	),
	_faces_internal(
		"report",
		"report",
		obj(
			{
				"asset": UUID_FIELD,
				"faces": {
					"type": "array",
					"maxItems": 200,
					"items": obj(
						{
							"box": {"type": "array", "items": {"type": "number"}, "maxItems": 4},
							"score": {"type": "number"},
							"embedding": {"type": "string", "maxLength": 4096},
							"thumb": {"type": "string", "maxLength": 16},
						},
						("box", "score", "embedding"),
					),
				},
				"error": {"type": "string", "maxLength": 500, "nullable": True},
				"permanent": BOOLEAN,
			},
			("asset",),
		),
		"Face worker: faces found in an asset",
	),
	_r("GET", "lens/memories", memories, "Photos and videos from this day in earlier years"),
	_r(
		"POST",
		"lens/albums/{id}/assets/remove",
		album_remove,
		"Remove assets from an album",
		body=obj({"ids": IDS}, ("ids",)),
	),
)
