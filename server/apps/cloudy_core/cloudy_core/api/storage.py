"""Storage and transfer API: upload tickets, logical references, download links.

Bytes never pass through Frappe: an upload ticket or download link is redeemed at the transfer
service (`/transfer/...`), which asks Core again (internal API) before and while serving it.
"""

from __future__ import annotations

import re
import time
import unicodedata
import uuid

import frappe
from frappe.utils import cint

from cloudy_core.api.router import ApiError, ApiRequest, ApiResponse, Route
from cloudy_core.api.schema import BOOLEAN, obj, string
from cloudy_core.settings import get_settings
from cloudy_core.storage import engine, layout, signing
from cloudy_core.storage import status as storage_status

UPLOADS_PATH = "/transfer/uploads/"
DOWNLOADS_PATH = "/transfer/download/"
SHA256 = {"type": "string", "pattern": r"[0-9a-f]{64}", "minLength": 64, "maxLength": 64}
UUID = {"type": "string", "format": "uuid"}
APP = {"type": "string", "enum": list(engine.APPS)}
MAX_SIZE = 1 << 50
# Shown inline (with a sandboxing CSP at the transfer service); everything else is an attachment.
INLINE_TYPES = re.compile(
	r"^(image/(jpeg|png|gif|webp|avif|heic|heif)|video/(mp4|quicktime|webm)|audio/(mpeg|mp4|ogg|wav|flac))$"
)
MEDIA_TYPES = re.compile(r"^(video|audio)/")
CONTENT_TYPE = re.compile(r"^[a-z0-9][a-z0-9!#$&^_.+-]{0,63}/[a-z0-9][a-z0-9!#$&^_.+-]{0,63}$")
# Other names of a type Cloudy already stores, kept under the one name it uses everywhere. iOS calls AVI "video/avi".
TYPE_ALIASES = {"video/avi": "video/x-msvideo", "video/msvideo": "video/x-msvideo"}


def clean_filename(value: str) -> str:
	"""A display name only (objects are stored by UUID): no paths, control characters or bidi tricks."""
	value = unicodedata.normalize("NFC", value or "")
	value = "".join(c for c in value if unicodedata.category(c)[0] != "C")
	value = value.replace("/", "_").replace("\\", "_").strip().strip(".")
	return value[:255] or "file"


def clean_content_type(value: str | None) -> str:
	value = (value or "").split(";")[0].strip().lower()
	return TYPE_ALIASES.get(value, value) if CONTENT_TYPE.match(value) else "application/octet-stream"


def _device_epoch() -> tuple[str | None, int]:
	data = frappe.session.data or {}
	return data.get("cloudy_device"), cint(data.get("cloudy_epoch"))


def link_context() -> tuple[str | None, int, str]:
	"""Device, session epoch and session tag that links issued in this request are bound to."""
	from cloudy_core import links
	from cloudy_core.identity import accounts
	from cloudy_core.storage import engine

	share = links.current()
	if share:  # public request through a share link: bound to the link and the owner's account state
		return None, cint(accounts.get_account(share.owner_user).session_epoch), ""
	device, epoch = _device_epoch()
	from cloudy_core.identity import oauth

	if device and (marker := oauth.link_session_marker()):  # native app: bound to its token family
		import hashlib

		return device, epoch, hashlib.sha256(b"cloudy-link-session\n" + marker.encode()).hexdigest()[:32]
	return device, epoch, engine.session_tag(frappe.session.sid) if device else ""


def link_claim() -> dict:
	from cloudy_core import links

	share = links.current()
	return {"ln": share.name} if share else {}


def _require_app(user: str, app: str) -> None:
	from cloudy_core.apps import app_role

	if app_role(app) not in frappe.get_roles(user):
		raise ApiError(403, "app_access_denied", "No access to this app", app=app)


# --- public ---------------------------------------------------------------------------------------------


def create_upload(request: ApiRequest):
	body = request.body
	_require_app(request.user, body["app"])
	device, epoch = _device_epoch()
	result = engine.create_upload(
		request.user,
		device,
		epoch,
		body["app"],
		clean_filename(body["filename"]),
		body["size"],
		clean_content_type(body.get("content_type")),
		body.get("sha256"),
	)
	if result.get("deduplicated"):
		return ApiResponse({"status": "deduplicated", "ref": result["ref"]}, 200)
	return ApiResponse(
		{
			"status": "ticketed",
			"upload_id": result["upload_id"],
			"ticket": result["ticket"],
			"expires_at": result["expires_at"],
			"protocol": "tus/1.0.0",
			"endpoint": UPLOADS_PATH,
			"headers": {"ticket": "Cloudy-Upload-Ticket", "session": "Cloudy-Upload-Token"},
		},
		201,
	)


def _upload_view(row) -> dict:
	return {
		"id": row.name,
		"app": row.app,
		"filename": row.filename,
		"size": row.size,
		"state": row.state,
		"created_at": row.creation,
		"last_activity_at": row.last_activity_at,
		"ref": row.ref,
		"failure_reason": row.failure_reason or None,
	}


UPLOAD_FIELDS = [
	"name",
	"app",
	"filename",
	"size",
	"state",
	"creation",
	"last_activity_at",
	"ref",
	"failure_reason",
]


def list_uploads(request: ApiRequest):
	rows = frappe.get_all(
		"Cloudy Upload Session",
		filters={"user": request.user},
		fields=UPLOAD_FIELDS,
		order_by="creation desc",
		limit=100,
	)
	return {"uploads": [_upload_view(r) for r in rows]}


def get_upload(request: ApiRequest):
	row = frappe.db.get_value(
		"Cloudy Upload Session",
		{"name": request.params["id"], "user": request.user},
		UPLOAD_FIELDS,
		as_dict=True,
	)
	if not row:
		raise ApiError(404, "upload_not_found", "Upload not found")
	return _upload_view(row)


def cancel_upload(request: ApiRequest):
	if not frappe.db.exists("Cloudy Upload Session", {"name": request.params["id"], "user": request.user}):
		raise ApiError(404, "upload_not_found", "Upload not found")
	engine.cancel_upload(request.user, request.params["id"])
	return ApiResponse(None, 204)


def usage(request: ApiRequest):
	from cloudy_core.api.router import admin_needs_two_factor, is_admin
	from cloudy_core.storage import volume_state

	admin = is_admin(request.user) and not admin_needs_two_factor(request.user)
	v = volume_state()
	# The server disk's free and total space is server-wide information: administrators only (2026-12-18).
	# Everyone gets `summary.account.available_bytes`, what their own account can still add.
	disk = (
		{"free_bytes": v.get("free_bytes"), "total_bytes": v.get("total_bytes")}
		if admin and v["ready"]
		else None
	)
	current = engine.usage(request.user)
	return {
		**current,
		"storage": storage_status(),
		"disk": disk,
		"summary": engine.summary(request.user, current, admin),
	}


def list_refs(request: ApiRequest):
	filters = {"user": request.user, "app": ["not in", engine.SCOPED_APPS]}
	if request.query.get("app"):
		filters["app"] = request.query["app"]
	limit = min(max(cint(request.query.get("limit")) or 100, 1), 500)
	refs = frappe.get_all(
		"Cloudy Object Ref",
		filters=filters,
		fields=["name", "blob", "app", "filename", "content_type", "size", "creation", "source"],
		order_by="creation desc",
		limit=limit,
	)
	return {"refs": [engine.ref_view(r) for r in refs]}


def get_ref(request: ApiRequest):
	return engine.ref_view(engine.get_ref(request.user, request.params["id"]))


def delete_ref(request: ApiRequest):
	engine.get_ref(request.user, request.params["id"])
	engine.delete_ref(request.user, request.params["id"])
	return ApiResponse(None, 204)


def copy_ref(request: ApiRequest):
	_require_app(request.user, request.body["app"])
	return ApiResponse(engine.copy_ref(request.user, request.params["id"], request.body["app"]), 201)


def _download(user: str, ref_id: str, attachment: bool) -> dict:
	ref = engine.get_ref(user, ref_id)
	_require_app(user, ref.app)
	return download_link(user, ref, attachment)


def download_link(user: str, ref, attachment: bool = False, filename: str | None = None) -> dict:
	"""A signed download link for `user`. The caller has authorised access to `ref` (an app may grant
	it to someone other than the owner; transfer re-checks through `cloudy_ref_readable`)."""
	blob = frappe.db.get_value(
		"Cloudy Blob", ref.blob, ["state", "object_key", "storage_path", "size", "sha256"], as_dict=True
	)
	if blob.state not in engine.LIVE_BLOB_STATES:
		raise ApiError(409, "object_unavailable", "The file is not available")
	settings = get_settings()
	content_type = clean_content_type(ref.content_type)
	ttl = (
		cint(settings.media_download_hours) * 3600
		if MEDIA_TYPES.match(content_type)
		else cint(settings.download_ttl_minutes) * 60
	)  # long enough to seek through a film
	expires = int(time.time()) + ttl
	device, epoch, session = link_context()
	token = signing.sign(
		{
			"typ": "download",
			"jti": str(uuid.uuid4()),
			"ref": ref.name,
			"key": blob.object_key,
			"pth": layout.effective(blob.object_key, blob.storage_path),
			"sub": user,
			"dev": device or "",
			"ep": epoch,
			"ss": session,
			"size": cint(blob.size),
			"name": clean_filename(filename or ref.filename),
			"ct": content_type,
			"inline": bool(INLINE_TYPES.match(content_type)) and not attachment,
			"exp": expires,
			**link_claim(),
		}
	)
	# Size and SHA-256 let a client that resumed a long download prove the file is whole.
	return {
		"url": DOWNLOADS_PATH + token,
		"expires_at": expires,
		"size": cint(blob.size),
		"sha256": blob.sha256,
	}


def create_download(request: ApiRequest):
	return _download(request.user, request.params["id"], bool((request.body or {}).get("attachment")))


def content(request: ApiRequest):
	"""Redirect to a fresh download link (usable directly as an <img> or <video> source)."""
	link = _download(request.user, request.params["id"], request.query.get("attachment") == "1")
	return ApiResponse(None, 302, {"Location": link["url"], "Cache-Control": "no-store"})


def admin_storage(_request: ApiRequest):
	from cloudy_core.storage import volume_state

	counts = dict(frappe.db.sql("select state, count(*) from `tabCloudy Blob` group by state"))
	stored = frappe.db.sql(
		"select coalesce(sum(size), 0) from `tabCloudy Blob` where state in ('committed', 'gc_candidate', 'pending', 'releasing', 'quarantining')"
	)[0][0]
	return {
		"volume": volume_state(),
		"blobs": counts,
		"stored_bytes": cint(stored),
		"active_uploads": frappe.db.count(
			"Cloudy Upload Session", {"state": ["in", engine.ACTIVE_SESSION_STATES]}
		),
		"reserved_bytes": engine._active_reserved("volume", "primary"),
		"server": engine.server_storage(),
	}


# --- internal (transfer service only) -------------------------------------------------------------------


def _b(request) -> dict:
	return request.body or {}


def i_open(r):
	engine.open_upload(_b(r)["upload_id"], _b(r)["size"])
	return {}


def i_check(r):
	return engine.check_upload(_b(r)["upload_id"]) or {}


def i_intent(r):
	b = _b(r)
	return engine.intent(b["upload_id"], b["size"], b["sha256"], b.get("server_hashed", False))


def i_commit(r):
	b = _b(r)
	return engine.commit(b["upload_id"], b["blob_id"], b.get("reconciled", False))


def i_fail(r):
	engine.fail_upload(_b(r)["upload_id"], _b(r).get("reason") or "failed")
	return {}


def i_cancel(r):
	engine.fail_upload(_b(r)["upload_id"], "cancelled_by_client", state="cancelled")
	return {}


def i_states(r):
	return {"states": engine.states(_b(r)["upload_ids"])}


def i_pending(_r):
	return {"blobs": engine.pending_blobs()}


def i_volume(r):
	engine.report_volume(_b(r))
	return {}


def i_access(r):
	b = _b(r)
	engine.check_access(
		b["ref_id"],
		b["object_key"],
		b["user"],
		b.get("device") or "",
		b.get("epoch", 0),
		b.get("session") or "",
		b.get("link") or "",
	)
	return {}


def i_access_many(r):
	"""Several access checks in one call: the transfer service batches the checks of thumbnails requested
	together (a gallery screen), so a screen costs one Core request instead of one per picture. Each item
	is checked exactly as by `storage/access`; a refusal only answers for its own item."""
	results = []
	for b in _b(r)["items"]:
		try:
			engine.check_access(
				b["ref_id"],
				b["object_key"],
				b["user"],
				b.get("device") or "",
				b.get("epoch", 0),
				b.get("session") or "",
				b.get("link") or "",
			)
			results.append({"status": 200})
		except ApiError as e:
			results.append({"status": e.status, "code": e.code})
	return {"results": results}


def i_archive(r):
	from cloudy_core.storage import archive

	return archive.resolve(_b(r))


def i_reconcile(r):
	return engine.reconcile_objects(_b(r)["keys"], _b(r)["started_at"])


def i_scrub_page(r):
	b = _b(r)
	rows = frappe.db.sql(
		"""select object_key, sha256, size, storage_path from `tabCloudy Blob`
		where state = 'committed' and object_key > %s order by object_key limit %s""",
		(b.get("after") or "", min(cint(b.get("limit") or 500), 1000)),
	)
	items = [{"key": k, "path": layout.effective(k, p), "sha256": h, "size": cint(n)} for k, h, n, p in rows]
	return {
		"items": items,
		"next": items[-1]["key"] if len(items) == min(cint(b.get("limit") or 500), 1000) else "",
	}


def i_scrub_report(r):
	"""A full integrity pass finished: kept for the administration page and audited."""
	import json

	from cloudy_core import audit

	b = _b(r)
	bad = (b.get("damaged") or []) + (b.get("missing") or [])
	result = {k: b.get(k) for k in ("started_at", "checked", "bytes", "seconds")}
	result.update(damaged=len(b.get("damaged") or []), missing=len(b.get("missing") or []))
	frappe.db.set_global("cloudy_last_scrub", json.dumps(result))
	audit.record("storage.scrub", outcome="failure" if bad else "success", keys=bad[:20], **result)
	return {}


def i_orphans(r):
	from cloudy_core import audit

	keys = _b(r)["keys"]
	if keys:
		audit.record("storage.orphans_quarantined", outcome="failure", count=len(keys), keys=keys[:20])
	return {}


def i_gc_claim(r):
	return engine.gc_claim(min(_b(r).get("limit", 100), 500))


def i_gc_done(r):
	b = _b(r)
	engine.gc_done(
		b.get("quarantined") or [],
		b.get("purged") or [],
		b.get("missing") or [],
		b.get("deleted") or [],
		b.get("failed") or [],
	)
	return {}


def i_gc_pause(r):
	seconds = _b(r).get("seconds", 0)
	engine.pause_gc(seconds) if seconds else engine.resume_gc()
	return {}


def i_relocate_claim(r):
	from cloudy_core.storage import relocate

	return relocate.claim(min(cint(_b(r).get("limit") or 100), 500))


def i_relocate_report(r):
	from cloudy_core.storage import relocate

	b = _b(r)
	return relocate.report(b.get("linked") or [], b.get("unlinked") or [], b.get("failed") or [])


def i_hold(r):
	"""A storage hold for an operation run by the transfer service (derived-file migration)."""
	from cloudy_core.storage import holds, relocate

	b = _b(r)
	if b.get("release"):
		holds.release(b["release"])
		return {}
	# A short settle: the caller polls until settled, well inside its HTTP timeout.
	got = holds.acquire(
		b["purpose"], cint(b.get("seconds") or 600), name=b.get("name"), note=b.get("note") or "", wait=5
	)
	return {**got, "leases": relocate.active_leases()}


def i_locate(r):
	"""The current recorded name of a live object (a download whose link predates a move)."""
	key = _b(r)["key"]
	row = frappe.db.get_value("Cloudy Blob", {"object_key": key}, ["state", "storage_path"], as_dict=True)
	if not row or row.state not in engine.LIVE_BLOB_STATES:
		raise ApiError(404, "not_found", "Not found")
	return {"path": layout.effective(key, row.storage_path)}


def i_reconcile_check(r):
	from cloudy_core.storage import reconcile

	b = _b(r)
	return reconcile.check(b["objects"], b["started_at"])


def i_reconcile_live(r):
	from cloudy_core.storage import reconcile

	b = _b(r)
	return reconcile.live_page(b.get("after") or "", b.get("limit") or 1000, b["started_at"])


def i_reconcile_missing(r):
	from cloudy_core.storage import reconcile

	b = _b(r)
	return reconcile.mark_missing(b["keys"], b["started_at"])


def i_quarantine_check(r):
	from cloudy_core.storage import reconcile

	return reconcile.quarantine_check(_b(r)["items"])


def i_quarantine_report(r):
	from cloudy_core.storage import reconcile

	b = _b(r)
	reconcile.quarantine_purged(cint(b.get("purged")), b.get("reported") or [])
	return {}


ID_BODY = obj({"upload_id": UUID}, ("upload_id",))
IDS = {"type": "array", "items": UUID, "maxItems": 1000}
KEYS = {"type": "array", "items": UUID, "maxItems": 200_000}
INT = {"type": "integer", "minimum": 0}
FOUND = {
	"type": "array",
	"maxItems": 1000,
	"items": obj({"key": UUID, "path": string(1, 200), "age": INT}, ("key", "path")),
}
ACCESS = obj(
	{
		"ref_id": UUID,
		"object_key": UUID,
		"user": string(1, 140),
		"device": string(0, 64),
		"epoch": INT,
		"session": string(0, 64),
		"link": string(0, 64),
	},
	("ref_id", "object_key", "user"),
)


def _internal(path, handler, body, summary):
	return Route("POST", "internal/" + path, handler, access="service", body=body, summary=summary)


ROUTES = (
	Route(
		"POST",
		"transfer/uploads",
		create_upload,
		status=201,
		summary="Request an upload ticket (or deduplicate)",
		body=obj(
			{
				"app": APP,
				"filename": string(1, 1024),
				"size": {"type": "integer", "minimum": 0, "maximum": MAX_SIZE},
				"content_type": string(0, 255),
				"sha256": SHA256,
			},
			("app", "filename", "size"),
		),
		errors=(
			"file_too_large",
			"quota_exceeded",
			"insufficient_storage",
			"storage_unavailable",
			"too_many_uploads",
			"app_access_denied",
		),
	),
	Route("GET", "transfer/uploads", list_uploads, summary="Recent uploads of this account"),
	Route("GET", "transfer/uploads/{id}", get_upload, summary="One upload", errors=("upload_not_found",)),
	Route(
		"DELETE",
		"transfer/uploads/{id}",
		cancel_upload,
		status=204,
		summary="Cancel an upload",
		errors=("upload_not_found", "upload_committed"),
	),
	Route("GET", "storage/usage", usage, summary="Quota, usage and reservations of this account"),
	Route(
		"GET",
		"storage/refs",
		list_refs,
		summary="Stored files of this account",
		query=obj({"app": APP, "limit": {"type": "integer", "minimum": 1, "maximum": 500}}),
	),
	Route("GET", "storage/refs/{id}", get_ref, summary="One stored file", errors=("not_found",)),
	Route(
		"DELETE",
		"storage/refs/{id}",
		delete_ref,
		status=204,
		summary="Delete a stored file (the bytes are collected once unreferenced)",
		errors=("not_found",),
	),
	Route(
		"POST",
		"storage/refs/{id}/copy",
		copy_ref,
		status=201,
		summary="Reference the same file from another app",
		body=obj({"app": APP}, ("app",)),
		errors=("not_found", "object_unavailable"),
	),
	Route(
		"POST",
		"storage/refs/{id}/download",
		create_download,
		summary="Time-limited download link",
		body=obj({"attachment": BOOLEAN}),
		errors=("not_found", "object_unavailable"),
	),
	Route(
		"GET",
		"storage/refs/{id}/content",
		content,
		status=302,
		summary="Redirect to a fresh download link",
		query=obj({"attachment": string(1, 1)}),
		errors=("not_found", "object_unavailable"),
	),
	Route(
		"GET",
		"admin/storage",
		admin_storage,
		access="admin",
		summary="Storage volume, objects and reservations",
	),
	_internal(
		"transfer/open",
		i_open,
		obj({"upload_id": UUID, "size": INT}, ("upload_id", "size")),
		"Redeem a ticket",
	),
	_internal("transfer/check", i_check, ID_BODY, "Is the upload still authorised"),
	_internal(
		"transfer/intent",
		i_intent,
		obj(
			{"upload_id": UUID, "size": INT, "sha256": SHA256, "server_hashed": BOOLEAN},
			("upload_id", "size", "sha256"),
		),
		"Record a pending Blob",
	),
	_internal(
		"transfer/commit",
		i_commit,
		obj({"upload_id": UUID, "blob_id": UUID, "reconciled": BOOLEAN}, ("upload_id", "blob_id")),
		"Commit an upload",
	),
	_internal(
		"transfer/fail",
		i_fail,
		obj({"upload_id": UUID, "reason": string(0, 80)}, ("upload_id",)),
		"Upload failed",
	),
	_internal("transfer/cancel", i_cancel, ID_BODY, "Upload cancelled by the client"),
	_internal(
		"transfer/states", i_states, obj({"upload_ids": IDS}, ("upload_ids",)), "States of staged uploads"
	),
	_internal("transfer/pending", i_pending, obj({}), "Pending Blobs to reconcile"),
	_internal(
		"storage/volume",
		i_volume,
		obj(
			{
				"ready": BOOLEAN,
				"writable": BOOLEAN,
				"reason": string(0, 64),
				"detail": string(0, 1024),
				"storage_id": string(0, 64),
				"fs_uuid": string(0, 64),
				"total_bytes": INT,
				"free_bytes": INT,
				"floor_bytes": INT,
				"used_bytes": INT,
				"reserved_bytes": INT,
				"checked_at": string(0, 64),
			}
		),
		"Volume report",
	),
	_internal(
		"storage/access",
		i_access,
		ACCESS,
		"Authorise a download or derived image",
	),
	_internal(
		"storage/access-many",
		i_access_many,
		obj({"items": {"type": "array", "items": ACCESS, "minItems": 1, "maxItems": 64}}, ("items",)),
		"Authorise several derived images at once",
	),
	_internal(
		"storage/archive",
		i_archive,
		obj(
			{
				"id": UUID,
				"user": string(1, 140),
				"device": string(0, 64),
				"epoch": INT,
				"session": string(0, 64),
				"link": string(0, 64),
			},
			("id", "user"),
		),
		"The files of a ZIP download that are still readable",
	),
	_internal(
		"storage/scrub/page",
		i_scrub_page,
		obj({"after": string(0, 64), "limit": INT}),
		"Committed objects with their checksums, in key order",
	),
	_internal(
		"storage/scrub/report",
		i_scrub_report,
		obj(
			{
				"started_at": string(1, 64),
				"checked": INT,
				"bytes": INT,
				"seconds": INT,
				"damaged": {"type": "array", "items": string(1, 64), "maxItems": 100000},
				"missing": {"type": "array", "items": string(1, 64), "maxItems": 100000},
			},
			("checked",),
		),
		"Result of an integrity pass",
	),
	_internal(
		"storage/reconcile",
		i_reconcile,
		obj({"keys": KEYS, "started_at": string(1, 64)}, ("keys", "started_at")),
		"Compare stored objects with Blobs",
	),
	_internal("storage/orphans", i_orphans, obj({"keys": KEYS}, ("keys",)), "Orphans quarantined"),
	_internal(
		"storage/reconcile/check",
		i_reconcile_check,
		obj({"objects": FOUND, "started_at": string(1, 64)}, ("objects", "started_at")),
		"Judge one page of stored files (unknown, stray)",
	),
	_internal(
		"storage/reconcile/live",
		i_reconcile_live,
		obj({"after": string(0, 36), "limit": INT, "started_at": string(1, 64)}, ("started_at",)),
		"One page of live objects and their recorded names",
	),
	_internal(
		"storage/reconcile/missing",
		i_reconcile_missing,
		obj({"keys": IDS, "started_at": string(1, 64)}, ("keys", "started_at")),
		"Report live objects whose file is absent",
	),
	_internal(
		"storage/quarantine/check",
		i_quarantine_check,
		obj(
			{
				"items": {
					"type": "array",
					"maxItems": 1000,
					"items": obj({"key": UUID, "kind": string(1, 16)}, ("key", "kind")),
				}
			},
			("items",),
		),
		"Which quarantined files may expire",
	),
	_internal(
		"storage/quarantine/report",
		i_quarantine_report,
		obj({"purged": INT, "reported": IDS}),
		"Quarantined files expired",
	),
	_internal(
		"storage/hold",
		i_hold,
		obj(
			{
				"purpose": {"type": "string", "enum": ["migration", "maintenance"]},
				"seconds": INT,
				"name": UUID,
				"note": string(0, 140),
				"release": UUID,
			}
		),
		"Take, renew or release a storage hold",
	),
	_internal("storage/locate", i_locate, obj({"key": UUID}, ("key",)), "Current name of a live object"),
	_internal("storage/relocate/claim", i_relocate_claim, obj({"limit": INT}), "Claim object moves"),
	_internal(
		"storage/relocate/report",
		i_relocate_report,
		obj(
			{
				"linked": {
					"type": "array",
					"maxItems": 1000,
					"items": obj(
						{"blob_id": UUID, "from": string(1, 200), "to": string(1, 200)},
						("blob_id", "from", "to"),
					),
				},
				"unlinked": {
					"type": "array",
					"maxItems": 1000,
					"items": obj({"blob_id": UUID, "path": string(1, 200)}, ("blob_id", "path")),
				},
				"failed": {
					"type": "array",
					"maxItems": 1000,
					"items": obj({"blob_id": UUID, "error": string(0, 2000)}, ("blob_id",)),
				},
			}
		),
		"Object moves done",
	),
	_internal("storage/gc/claim", i_gc_claim, obj({"limit": INT}), "Claim garbage"),
	_internal(
		"storage/gc/done",
		i_gc_done,
		obj(
			{
				"quarantined": IDS,
				"purged": IDS,
				"missing": IDS,
				"deleted": IDS,
				"failed": {
					"type": "array",
					"maxItems": 1000,
					"items": obj(
						{"blob_id": UUID, "error": {"type": "string", "maxLength": 2000}}, ("blob_id",)
					),
				},
			}
		),
		"Garbage processed",
	),
	_internal(
		"storage/gc/pause",
		i_gc_pause,
		obj({"seconds": INT}),
		"Pause (seconds > 0) or resume garbage collection",
	),
)
