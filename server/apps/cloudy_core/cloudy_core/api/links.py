"""Share links: the owner's routes (create, list, change, revoke) and the public routes a visitor uses
without an account (open, unlock with the password, browse, download). See cloudy_core.links."""

from __future__ import annotations

import frappe

from cloudy_core import links
from cloudy_core.api.router import ApiError, ApiRequest, ApiResponse, Route
from cloudy_core.api.schema import BOOLEAN, obj, string
from cloudy_core.timeutil import to_system

TARGET = {"type": "string", "enum": ["drive_node", "lens_asset", "lens_album"]}
WHEN = {"type": "string", "maxLength": 40, "nullable": True}
PASSWORD = string(4, 128)


def _when(value):
	if not value:
		return None
	try:
		return to_system(value)
	except Exception:
		raise ApiError(
			400, "validation_error", "Invalid request", errors=[{"field": "expires_at", "message": "invalid"}]
		) from None


def list_links(r: ApiRequest):
	return {"links": links.list_for(r.user, r.query.get("target_type"), r.query.get("target_id"))}


def create_link(r: ApiRequest):
	b = r.body
	view = links.create(
		r.user,
		b["target_type"],
		b["target_id"],
		_when(b.get("expires_at")),
		b.get("password"),
		b.get("allow_download", True),
	)
	return ApiResponse(view, 201)


def update_link(r: ApiRequest):
	b = dict(r.body)
	if "expires_at" in b:
		b["expires_at"] = _when(b["expires_at"])
	return links.update(r.user, r.params["id"], b)


def revoke_link(r: ApiRequest):
	links.revoke(r.user, r.params["id"])
	return ApiResponse(None, 204)


# --- public ---------------------------------------------------------------------------------------------


def _grant() -> str | None:
	request = getattr(frappe.local, "request", None)
	return request.headers.get("X-Cloudy-Link-Grant") if request else None


def _owner_name(user: str) -> str:
	return frappe.db.get_value("User", user, "full_name") or ""


def open_public(r: ApiRequest):
	token = r.params["token"]
	try:
		row = links.open_link(token, _grant())
	except ApiError as e:
		if e.code == "password_required":
			return ApiResponse({"password_required": True}, 401)
		raise
	return {
		"password_required": False,
		"target_type": row.target_type,
		"title": row.title,
		"owner_name": _owner_name(row.owner_user),
		"expires_at": row.expires_at,
		"allow_download": bool(row.allow_download),
	}


def unlock_public(r: ApiRequest):
	from cloudy_core.net import client_ip

	return links.unlock(r.params["token"], r.body.get("password", ""), client_ip())


def content_public(r: ApiRequest):
	row = links.open_link(r.params["token"], _grant())
	return links.target(row.target_type).content(row, dict(r.query))


def download_public(r: ApiRequest):
	from cloudy_core.api.storage import download_link

	row = links.open_link(r.params["token"], _grant())
	if not row.allow_download:
		raise ApiError(403, "download_not_allowed", "The owner allows viewing only")
	ref, filename = links.target(row.target_type).download_ref(row, (r.body or {}).get("item_id"))
	return download_link(
		row.owner_user, ref, attachment=bool((r.body or {}).get("attachment")), filename=filename
	)


def archive_public(r: ApiRequest):
	from cloudy_core.storage import archive

	row = links.open_link(r.params["token"], _grant())
	if not row.allow_download:
		raise ApiError(403, "download_not_allowed", "The owner allows viewing only")
	target = links.target(row.target_type)
	if not hasattr(target, "archive_entries"):
		raise ApiError(404, "not_found", "Not found")
	title, entries = target.archive_entries(row, r.body or {})
	return archive.issue(row.owner_user, title, entries)


ROUTES = (
	Route(
		"GET",
		"links",
		list_links,
		query=obj({"target_type": TARGET, "target_id": string(1, 64)}),
		summary="My share links (optionally of one item)",
	),
	Route(
		"POST",
		"links",
		create_link,
		body=obj(
			{
				"target_type": TARGET,
				"target_id": string(1, 64),
				"expires_at": WHEN,
				"password": PASSWORD,
				"allow_download": BOOLEAN,
			},
			("target_type", "target_id"),
		),
		summary="Create a share link",
	),
	Route(
		"PATCH",
		"links/{id}",
		update_link,
		body=obj(
			{"expires_at": WHEN, "password": PASSWORD, "clear_password": BOOLEAN, "allow_download": BOOLEAN}
		),
		summary="Change a share link (expiry, password, downloads)",
	),
	Route("POST", "links/{id}/revoke", revoke_link, summary="Revoke a share link"),
	Route(
		"GET", "public/links/{token}", open_public, access="guest", summary="Open a share link (no account)"
	),
	Route(
		"POST",
		"public/links/{token}/unlock",
		unlock_public,
		access="guest",
		body=obj({"password": string(0, 128)}, ("password",)),
		summary="Unlock a password-protected share link",
	),
	Route(
		"GET",
		"public/links/{token}/content",
		content_public,
		access="guest",
		query=obj({"folder": string(1, 64), "before": string(1, 80)}),
		summary="What a share link shows (a file, a folder's items, a photo, an album's items)",
	),
	Route(
		"POST",
		"public/links/{token}/download",
		download_public,
		access="guest",
		body=obj({"item_id": string(1, 64), "attachment": BOOLEAN}),
		summary="Download an original through a share link (if the owner allows it)",
	),
	Route(
		"POST",
		"public/links/{token}/archive",
		archive_public,
		access="guest",
		body=obj({"folder": string(1, 64)}),
		summary="Download everything a share link shows (or one of its folders) as a ZIP",
	),
)
