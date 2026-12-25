"""Lens API routes (all require Lens access; ownership checks are in cloudy_lens.lens)."""

from __future__ import annotations

import frappe
from cloudy_core.api.router import ApiError, ApiRequest, ApiResponse, Route
from cloudy_core.api.schema import BOOLEAN, obj, result, string
from cloudy_core.storage import status as storage_status

from cloudy_lens import lens, placement
from cloudy_lens.sources import CHOICES as VIDEO_SOURCES

ID = {"type": "string", "pattern": r"[0-9a-f-]{36}", "minLength": 36, "maxLength": 36}
IDS = {"type": "array", "items": ID, "minItems": 1, "maxItems": 500}
SHA256 = {"type": "string", "pattern": r"[0-9a-f]{64}", "minLength": 64, "maxLength": 64}
DATETIME = string(10, 40)
# A backup source: "<kind>:<id>", such as a device's photo-library id (the same rule as library imports).
BACKUP_SOURCE = {
	"type": "string",
	"pattern": r"^[a-z]{2,16}:[A-Za-z0-9._-]{1,64}$",
	"minLength": 4,
	"maxLength": 81,
}

# Upload origin evidence v1 (D-175, LENS-SOURCE-EVIDENCE.md §3): PhotoKit subtypes and source type, and
# membership in albums the device matched against the served list of known apps (never other album titles).
ORIGIN = obj(
	{
		"v": {"type": "integer", "minimum": 1, "maximum": 1},
		"client": string(1, 32),
		"subtypes": {"type": "array", "items": string(1, 32), "maxItems": 16},
		"source_type": string(1, 32),
		"app_albums": {"type": "array", "items": string(1, 32), "maxItems": 16},
		"known_apps_version": {"type": "integer", "minimum": 1},
		"created_at": string(10, 40),
	},
	("v",),
)
LIBRARY_ID = ID
DEVICE_ALBUM = obj(
	{
		"key": string(1, 255),
		"title": string(1, 255),
		"folder": {"type": "string", "maxLength": 255},
		"kind": string(1, 16),
		"count": {"type": "integer", "minimum": 0},
		"selected": BOOLEAN,
		"never": BOOLEAN,
	},
	("key", "title"),
)
MEMBER = obj({"key": BACKUP_SOURCE, "sha256": SHA256}, ("key",))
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
_DAY = {"type": "string", "pattern": r"^\d{4}-(0[1-9]|1[0-2])-(0[1-9]|[12]\d|3[01])$"}
SCOPE = obj(
	{
		"view": {"type": "string", "enum": list(lens.VIEWS)},
		"album": ID,
		"person": ID,
		"place": string(3, 440),
		"day": _DAY,
	}
)
_ORDER = {"type": "string", "enum": ["desc", "asc"]}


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
	"""The view and its subject (an album, a person, a place key or a partnership). `lens._scope` checks the
	locked folder's unlock and resolves a partnership to its library owner itself."""
	q = request.query
	return q.get("view", "timeline"), q.get("album") or q.get("person") or q.get("place") or q.get("day")


def _folder_parent(request: ApiRequest) -> str:
	import re

	p = request.params
	parent = "-".join(x for x in (p.get("year"), p.get("month"), p.get("day")) if x)
	if parent and not re.fullmatch(r"\d{4}(-(0[1-9]|1[0-2])(-(0[1-9]|[12]\d|3[01]))?)?", parent):
		raise ApiError(404, "not_found", "Not found")
	return parent


def folders(request: ApiRequest):
	parent = _folder_parent(request)
	return {
		"parent": parent or None,
		"folders": lens.folders(request.user, parent, request.query.get("order", "desc")),
	}


def folder_items(request: ApiRequest):
	q = request.query
	return lens.folder_items(
		request.user,
		_folder_parent(request),
		q.get("order", "desc"),
		q.get("after", ""),
		q.get("limit") or 200,
	)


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


def recipients(request: ApiRequest):
	from cloudy_core import collab

	return collab.recipients("lens", request.user, request.query.get("q", ""))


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
	body = request.body or {}
	if body.get("background"):
		return lens.request_empty_trash(request.user)
	deleted, remaining = lens.empty_trash(request.user, limit=body.get("limit"))
	return {"deleted": deleted, "remaining": remaining}


def trash_status(request: ApiRequest):
	return lens.trash_status(request.user)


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
	# Backup identity (a device's photo-library id): an item backed up once is never uploaded again, whatever
	# happens to the app's own records (reinstall, another device signed in to the same library).
	source = None
	if b.get("source"):
		from cloudy_lens import importer

		source = importer._source(b["source"])
		done = frappe.db.get_value("Lens Asset", {"owner_user": user, "source": source}, "name")
		if done:
			return ApiResponse(
				{"status": "duplicate", "asset": _views([lens.asset(done, user)], user)[0]}, 200
			)
	from cloudy_lens import devicesync

	origin = devicesync.clean_origin(b.get("origin"))
	if b.get("sha256"):
		existing = frappe.db.get_value("Lens Asset", {"owner_user": user, "sha256": b["sha256"]}, "name")
		if existing:
			if source and not frappe.db.get_value("Lens Asset", existing, "source"):
				frappe.db.set_value("Lens Asset", existing, "source", source, update_modified=False)
			if origin and not frappe.db.get_value("Lens Asset", existing, "origin"):
				frappe.db.set_value("Lens Asset", existing, "origin", origin, update_modified=False)
			# Another device backed it up: album memberships waiting for this item resolve now.
			devicesync.asset_arrived(user, existing, source, b["sha256"])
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
		asset_id, duplicate = lens.create_asset(
			user, ref, taken_hint, album, {"source": source, "origin": origin}
		)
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
			"source": source,
			"origin": origin,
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


def put_album_pins(request: ApiRequest):
	from cloudy_lens import pins

	return {"albums": pins.set_pins(request.user, request.body["albums"])}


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


def person_correct(request: ApiRequest):
	b = request.body
	return _faces().correct(
		request.user, request.params["id"], b["ids"], b["action"], b.get("target"), b.get("name")
	)


def person_review(request: ApiRequest):
	return _faces().request_review(request.user, request.params["id"])


def person_review_status(request: ApiRequest):
	return _faces().review_status(request.user, request.params["id"])


def person_review_undo(request: ApiRequest):
	return _faces().review_undo(request.user, str((request.body or {}).get("run") or ""))


def person_review_dismiss(request: ApiRequest):
	_faces().dismiss_review(request.user, str((request.body or {}).get("run") or ""))
	return ApiResponse(None, 204)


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


# --- photo backup (native apps) --------------------------------------------------------------------------


def backup_state(request: ApiRequest):
	"""Which of these backup sources the caller's library already holds (asset id per source): the app
	reconciles its own records with it after a reinstall or a lost database, so nothing is uploaded twice.
	Trashed assets count as held (deleted on purpose in Cloudy: not backed up again)."""
	from cloudy_lens import importer

	sources = [importer._source(s) for s in request.body["sources"]]
	return {"assets": importer._assets_by_source(request.user, sources)}


def backup_live(request: ApiRequest):
	"""Pairs Live Photo stills with their motion videos by backup source (both parts uploaded first): the
	video is hidden from the timeline and plays from the still, as for imported libraries."""
	from cloudy_lens import importer

	pairs = request.body["pairs"]
	wanted = [importer._source(s) for p in pairs for s in (p["photo"], p["video"])]
	ids = importer._assets_by_source(request.user, wanted)
	linked = 0
	for p in pairs:
		photo, video = ids.get(p["photo"]), ids.get(p["video"])
		if photo and video and photo != video:
			frappe.db.set_value("Lens Asset", photo, "live_video", video, update_modified=False)
			frappe.db.set_value("Lens Asset", video, "hidden", 1, update_modified=False)
			placement.relocate_assets([photo])  # the motion video joins its still's folder
			linked += 1
	return {"linked": linked, "missing": len(pairs) - linked}


MATCH_WINDOW = 14 * 3600  # seconds: a device time and a file's local time can differ by a time zone


def backup_match(request: ApiRequest):
	"""Which of the caller's not-yet-backed-up items probably exist already (uploaded from another device or
	the web): same file name, taken within a time-zone difference. Only a hint to send those first: the
	upload's content check confirms each one, and identical content is adopted without its bytes (feature
	lens.match_v1). Names and times are only compared, never stored."""
	from cloudy_core.timeutil import to_system

	items = []
	for i in request.body["items"]:
		try:
			items.append((i["source"], i["name"], to_system(i["taken"])))
		except Exception:
			continue  # an unreadable time: no hint for that item
	if not items:
		return {"likely": []}
	rows = frappe.db.sql(
		"""select filename, taken_at, source from `tabLens Asset`
		where owner_user = %s and trashed = 0 and filename in %s and taken_at is not null""",
		(request.user, tuple({name for _, name, _ in items})),
		as_dict=True,
	)
	by_name: dict[str, list] = {}
	for r in rows:
		by_name.setdefault(r.filename.lower(), []).append(r)
	likely = [
		source
		for source, name, taken in items
		if any(
			r.source != source and abs((r.taken_at - taken).total_seconds()) <= MATCH_WINDOW
			for r in by_name.get(name.lower(), [])
		)
	]
	return {"likely": likely}


def backup_alternates(request: ApiRequest):
	"""Stacks other files of a backed-up photo under it, by backup source (both uploaded first): a RAW
	file and the unedited original stay behind the photo; a later edit becomes the stack's main photo
	(earlier renderings stay in the stack). Nothing is replaced or deleted (feature lens.alternates_v1)."""
	from cloudy_lens import importer, stacks

	items = request.body["items"]
	wanted = [importer._source(s) for i in items for s in (i["photo"], i["part"])]
	ids = importer._assets_by_source(request.user, wanted)
	stacked = 0
	for i in items:
		photo, part = ids.get(importer._source(i["photo"])), ids.get(importer._source(i["part"]))
		if not photo or not part or photo == part:
			continue
		if i["kind"] == "edit":
			cover = part
		else:
			current = frappe.db.get_value("Lens Asset", {"name": photo, "owner_user": request.user}, "stack")
			cover = (current and frappe.db.get_value("Lens Stack", current, "cover")) or photo
		stacks.create(request.user, [photo, part], cover)
		stacked += 1
	return {"stacked": stacked, "missing": len(items) - stacked}


# --- device libraries and album synchronization (D-175) ------------------------------------------------


def known_apps(_request: ApiRequest):
	from cloudy_lens import devicesync

	return devicesync.known_apps()


def organize_status(request: ApiRequest):
	from cloudy_lens import organize

	return organize.status(request.user)


def organize_settings(request: ApiRequest):
	from cloudy_lens import organize

	return organize.set_enabled(request.user, bool(request.body["enabled"]))


def organize_run(request: ApiRequest):
	from cloudy_lens import organize

	status = organize.status(request.user)
	if not status["enabled"]:
		raise ApiError(409, "organize_off", "Library organisation is turned off")
	organize.schedule(request.user)
	return {"scheduled": True}


def video_sources(request: ApiRequest):
	from cloudy_lens import sources

	return sources.answer(request.user, request.body["ids"], request.body.get("source"))


def admin_recheck(request: ApiRequest):
	from cloudy_lens import recheck

	return recheck.overview((request.query or {}).get("user") or request.user)


def admin_recheck_start(request: ApiRequest):
	from cloudy_core import audit

	from cloudy_lens import recheck

	out = recheck.start(request.user, request.body)
	audit.record("lens.recheck_start", target=request.body["user"], scope=request.body["scope"])
	return out


def admin_recheck_control(request: ApiRequest):
	from cloudy_core import audit

	from cloudy_lens import recheck

	out = recheck.control(request.params["action"])
	audit.record("lens.recheck_" + request.params["action"])
	return out


def backup_evidence(request: ApiRequest):
	from cloudy_lens import devicesync, importer

	items = [{**i, "source": importer._source(i["source"])} for i in request.body["items"]]
	return devicesync.update_evidence(request.user, items)


def device_libraries(request: ApiRequest):
	from cloudy_lens import devicesync

	return {"libraries": devicesync.libraries(request.user)}


def put_device_library(request: ApiRequest):
	from cloudy_lens import devicesync

	device, _epoch = _ctx()
	return devicesync.put_library(request.user, request.params["id"], device, request.body)


def forget_device_library(request: ApiRequest):
	from cloudy_lens import devicesync

	return devicesync.forget_library(request.user, request.params["id"])


def device_albums(request: ApiRequest):
	from cloudy_lens import devicesync

	return {"albums": devicesync.list_albums(request.user, request.params["id"])}


def upsert_device_albums(request: ApiRequest):
	from cloudy_lens import devicesync

	return {"albums": devicesync.upsert_albums(request.user, request.params["id"], request.body["albums"])}


def device_album_members(request: ApiRequest):
	from cloudy_lens import devicesync

	return devicesync.members(request.user, request.params["id"], request.params["album"], request.body)


def device_album_gone(request: ApiRequest):
	from cloudy_lens import devicesync

	return devicesync.album_gone(request.user, request.params["id"], request.params["album"])


def device_album_action(request: ApiRequest):
	from cloudy_lens import devicesync

	b = request.body
	if b["action"] == "link":
		if not b.get("album"):
			raise ApiError(
				400,
				"validation_error",
				"Invalid request",
				errors=[{"field": "album", "message": "is required"}],
			)
		return devicesync.link_existing(
			request.user, request.params["id"], request.params["album"], b["album"]
		)
	return devicesync.action(request.user, request.params["id"], request.params["album"], b)


def device_albums_reconcile(request: ApiRequest):
	from cloudy_lens import devicesync

	hashes = {h["album"]: h["hash"] for h in request.body["hashes"]}
	return devicesync.reconcile(request.user, request.params["id"], hashes)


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
	_r(
		"GET",
		"lens/folders",
		folders,
		"Folders: years of capture with item counts and a cover (the timeline's items)",
		query=obj({"order": _ORDER}),
	),
	_r(
		"GET",
		"lens/folders/{year}",
		folders,
		"Folders: the months of a year with item counts and a cover",
		query=obj({"order": _ORDER}),
		errors=("not_found",),
	),
	_r(
		"GET",
		"lens/folders/{year}/{month}",
		folders,
		"Folders: the days of a month with item counts and a cover",
		query=obj({"order": _ORDER}),
		errors=("not_found",),
	),
	_r(
		"GET",
		"lens/folders/{year}/{month}/{day}",
		folder_items,
		"Folders: the items of one day, a page at a time (next: the id to pass as after)",
		query=obj({"order": _ORDER, "after": ID, "limit": {"type": "string", "pattern": r"^[1-9]\d{0,2}$"}}),
		errors=("not_found", "validation_error"),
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
	_r(
		"POST",
		"lens/trash/empty",
		empty_trash,
		"Delete everything in the trash for good. `background`: the server deletes it in the background "
		"(follow with GET lens/trash/status). Otherwise a step of at most 25 items: call again while "
		"`remaining` is above 0",
		body=obj(
			{"limit": {"type": "integer", "minimum": 1, "maximum": 500}, "background": {"type": "boolean"}}
		),
	),
	_r(
		"GET", "lens/trash/status", trash_status, "Progress of a permanent deletion running in the background"
	),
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
				"source": BACKUP_SOURCE,
				# Feature lens.origin_v1 (D-175): where the item was saved on the device.
				"origin": ORIGIN,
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
	_r(
		"POST",
		"lens/backup/state",
		backup_state,
		"Which backup sources (a device's photo-library ids) the library already holds",
		body=obj(
			{"sources": {"type": "array", "items": BACKUP_SOURCE, "minItems": 1, "maxItems": 1000}},
			("sources",),
		),
		response=result({"assets": {"type": "object", "additionalProperties": {"type": "string"}}}),
	),
	_r(
		"POST",
		"lens/backup/live",
		backup_live,
		"Pair backed-up Live Photo stills with their motion videos, by backup source",
		body=obj(
			{
				"pairs": {
					"type": "array",
					"minItems": 1,
					"maxItems": 500,
					"items": obj({"photo": BACKUP_SOURCE, "video": BACKUP_SOURCE}, ("photo", "video")),
				}
			},
			("pairs",),
		),
		response=result({"linked": {"type": "integer"}, "missing": {"type": "integer"}}),
	),
	_r(
		"POST",
		"lens/backup/match",
		backup_match,
		"Which not-yet-backed-up items probably exist already, by file name and time (a hint, never proof)",
		body=obj(
			{
				"items": {
					"type": "array",
					"minItems": 1,
					"maxItems": 500,
					"items": obj(
						{"source": BACKUP_SOURCE, "name": string(1, 255), "taken": DATETIME},
						("source", "name", "taken"),
					),
				}
			},
			("items",),
		),
		response=result({"likely": {"type": "array", "items": BACKUP_SOURCE}}),
	),
	_r(
		"POST",
		"lens/backup/alternates",
		backup_alternates,
		"Stack a backed-up photo's RAW file, unedited original or later edit under it, by backup source",
		body=obj(
			{
				"items": {
					"type": "array",
					"minItems": 1,
					"maxItems": 500,
					"items": obj(
						{
							"photo": BACKUP_SOURCE,
							"part": BACKUP_SOURCE,
							"kind": {"type": "string", "enum": ["raw", "original", "edit"]},
						},
						("photo", "part", "kind"),
					),
				}
			},
			("items",),
		),
		response=result({"stacked": {"type": "integer"}, "missing": {"type": "integer"}}),
	),
	_r(
		"GET",
		"lens/known-apps",
		known_apps,
		"Album titles of known apps, matched on the device for origin evidence",
		response=result(
			{
				"version": {"type": "integer"},
				"apps": {
					"type": "array",
					"items": result(
						{"id": {"type": "string"}, "titles": {"type": "array", "items": {"type": "string"}}}
					),
				},
			}
		),
	),
	_r(
		"GET",
		"lens/organize",
		organize_status,
		"Library organisation: whether it is on, its system albums and the last run",
	),
	_r(
		"PUT",
		"lens/organize",
		organize_settings,
		"Turn library organisation on or off (system albums are kept when it is turned off)",
		body=obj({"enabled": {"type": "boolean"}}, ("enabled",)),
	),
	_r("POST", "lens/organize/run", organize_run, "Organise the library now (in the background)"),
	_r(
		"POST",
		"lens/video-sources",
		video_sources,
		"Say where videos come from (none: let Cloudy decide again); their intelligent albums follow",
		body=obj(
			{
				"ids": {"type": "array", "items": UUID_FIELD, "minItems": 1, "maxItems": 200},
				"source": {"type": "string", "enum": list(VIDEO_SOURCES), "nullable": True},
			},
			("ids",),
		),
		errors=("not_found",),
	),
	_r(
		"POST",
		"lens/backup/evidence",
		backup_evidence,
		"Origin evidence for items already backed up, by backup source (no re-upload)",
		body=obj(
			{
				"items": {
					"type": "array",
					"minItems": 1,
					"maxItems": 500,
					"items": obj({"source": BACKUP_SOURCE, "origin": ORIGIN}, ("source", "origin")),
				}
			},
			("items",),
		),
		response=result({"updated": {"type": "integer"}, "unknown": {"type": "integer"}}),
	),
	_r(
		"GET",
		"lens/device-libraries",
		device_libraries,
		"The account's device photo libraries and their backup status",
	),
	_r(
		"PUT",
		"lens/device-libraries/{id}",
		put_device_library,
		"Register or refresh this device's photo library (name, evidence setting, backup status)",
		body=obj(
			{
				"label": string(0, 80),
				"platform": {"type": "string", "enum": ["ios"]},
				"evidence": BOOLEAN,
				"backup": obj(
					{
						"completed_at": string(10, 40),
						"backed_up": {"type": "integer", "minimum": 0},
						"pending": {"type": "integer", "minimum": 0},
						"failed": {"type": "integer", "minimum": 0},
					}
				),
			}
		),
		errors=("not_found",),
	),
	_r(
		"DELETE",
		"lens/device-libraries/{id}",
		forget_device_library,
		"Forget a device library: synced albums become normal albums; no photo is deleted",
		errors=("not_found",),
	),
	_r("GET", "lens/device-libraries/{id}/albums", device_albums, "The device's albums and their sync state"),
	_r(
		"POST",
		"lens/device-libraries/{id}/albums",
		upsert_device_albums,
		"The device's albums as it sees them (titles, folders, counts, selection)",
		body=obj(
			{"albums": {"type": "array", "items": DEVICE_ALBUM, "minItems": 1, "maxItems": 500}}, ("albums",)
		),
	),
	_r(
		"POST",
		"lens/device-libraries/{id}/albums/reconcile",
		device_albums_reconcile,
		"Which device albums differ, from a hash of each album's sorted member keys",
		body=obj(
			{
				"hashes": {
					"type": "array",
					"maxItems": 500,
					"items": obj({"album": ID, "hash": SHA256}, ("album", "hash")),
				}
			},
			("hashes",),
		),
	),
	_r(
		"POST",
		"lens/device-libraries/{id}/albums/{album}/members",
		device_album_members,
		"Membership of a device album: a diff on base_version, or full membership in pages",
		body=obj(
			{
				"base_version": {"type": "integer", "minimum": 0},
				"add": {"type": "array", "items": MEMBER, "maxItems": 1000},
				"remove": {"type": "array", "items": BACKUP_SOURCE, "maxItems": 1000},
				"full": obj({"epoch": {"type": "integer", "minimum": 1}, "last": BOOLEAN}, ("epoch", "last")),
			}
		),
		errors=("version_conflict", "not_found"),
	),
	_r(
		"POST",
		"lens/device-libraries/{id}/albums/{album}/gone",
		device_album_gone,
		"The album no longer exists on the device (its Lens album stays)",
	),
	_r(
		"POST",
		"lens/device-libraries/{id}/albums/{album}/action",
		device_album_action,
		"The person's choice: add back, use the device title, unlink, link to an album, delete the album",
		body=obj(
			{
				"action": {
					"type": "string",
					"enum": ["add_back", "use_device_title", "unlink", "link", "delete_album", "forget_gone"],
				},
				"album": ID,
				"assets": {"type": "array", "items": ID, "maxItems": 1000},
			},
			("action",),
		),
		errors=("not_found", "still_on_device"),
	),
	_r(
		"GET",
		"lens/albums",
		list_albums,
		"The caller's albums, recently changed first; `pinned` gives the place of a pinned one",
	),
	_r(
		"PUT",
		"lens/album-pins",
		put_album_pins,
		"Pin, unpin and reorder albums: the pinned albums in their order (the account's preference)",
		body=obj({"albums": {"type": "array", "items": ID, "maxItems": 50}}, ("albums",)),
		errors=("not_found",),
	),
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
	_r(
		"GET",
		"lens/recipients",
		recipients,
		"Accounts of this server with Lens that an album or the library can be shared with (not the caller)",
		query=obj({"q": string(0, 100)}),
	),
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
		"GET",
		"admin/lens/organizer",
		admin_recheck,
		access="admin",
		query=obj({"user": {"type": "string", "maxLength": 140}}),
		summary="Photo Organiser: counts of one account and the open re-evaluation",
	),
	Route(
		"POST",
		"admin/lens/organizer",
		admin_recheck_start,
		access="admin",
		body=obj(
			{
				"user": {"type": "string", "maxLength": 140},
				"scope": {"type": "string", "enum": ["all", "album", "unclassified", "uncertain"]},
				"category": {"type": "string", "maxLength": 32, "nullable": True},
				"kind": {"type": "string", "enum": ["photo", "video"], "nullable": True},
				"recreate": BOOLEAN,
			},
			("user", "scope"),
		),
		summary="Start a re-evaluation of intelligent albums (one at a time)",
	),
	Route(
		"POST",
		"admin/lens/organizer/{action}",
		admin_recheck_control,
		access="admin",
		summary="Pause, resume or cancel the open re-evaluation (action)",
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
							# A Lens asset, a Smart Scan page "scan:<analysis>:<page>" (D-192), or a rendered page
							# of a PDF without a text layer "scan:<analysis>:<file>:<page>" (D-194), or a frame of a
							# video "look:<asset>:<frame>" (D-217).
							"asset": {
								"type": "string",
								"pattern": r"^([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}|scan:[0-9a-f-]{36}:[0-9](:[0-7])?|look:[0-9a-f-]{36}:[1-8])$",
							},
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
				"cover_auto": BOOLEAN,
			}
		),
	),
	_r(
		"POST",
		"lens/people/review/undo",
		person_review_undo,
		"Undo a group check",
		body=obj({"run": {"type": "string", "pattern": "^[0-9a-f]{32}$"}}, ("run",)),
	),
	_r(
		"POST",
		"lens/people/review/dismiss",
		person_review_dismiss,
		"Hide the result of a group check",
		body=obj({"run": {"type": "string", "pattern": "^[0-9a-f]{32}$"}}, ("run",)),
		status=204,
	),
	_r("GET", "lens/people/{id}/review", person_review_status, "The latest check of a person's group"),
	_r(
		"POST",
		"lens/people/{id}/review",
		person_review,
		"Start checking a person's group in the background with the current recognition rule: other people in "
		"it become people of their own, faces that fit nobody are left unassigned (faces the user placed never "
		"move). One check per person at a time; follow it with GET.",
	),
	_r(
		"POST",
		"lens/people/{id}/correct",
		person_correct,
		"Corrections from a person's photos: this person's faces in them leave the person (remove), move to "
		"another person (move) or a new one (new), or one becomes the person's picture (cover). Photos and "
		"the other people in them are not changed.",
		body=obj(
			{
				"ids": IDS,
				"action": {"type": "string", "enum": ["remove", "move", "new", "cover"]},
				"target": {**ID, "nullable": True},
				"name": {"type": "string", "maxLength": 120, "nullable": True},
			},
			("ids", "action"),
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
							"quality": {"type": "number", "nullable": True},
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
							"quality": {"type": "number", "nullable": True},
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
	_faces_internal(
		"quality",
		"quality_report",
		obj(
			{
				"asset": UUID_FIELD,
				"faces": {
					"type": "array",
					"maxItems": 64,
					"items": obj(
						{
							"id": {"type": "string", "maxLength": 140},
							"quality": {"type": "number", "nullable": True},
						},
						("id",),
					),
				},
			},
			("asset", "faces"),
		),
		"Face worker: picture quality of faces",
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
