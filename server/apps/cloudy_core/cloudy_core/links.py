"""Share links: open a Drive item or a Lens photo or album without a Cloudy account.

Apps describe what can be shared through the `cloudy_share_targets` hook (target type -> module with
`describe`, `covers`, `content`, `download_ref`). Core keeps the links: random tokens (only their hash is
looked up; an encrypted copy lets the owner copy the link again), optional expiry and password, revocation,
audit. Downloads and thumbnails opened through a link carry the link id; transfer re-checks it on every
request (cached 5 s), so revoking or expiring a link ends every URL made from it.

Links work only where Cloudy itself is reachable (local network, Tailscale): Cloudy is not published to
the internet, and links do not change that."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import time

import frappe
from frappe.utils import add_days, cint, get_datetime, now_datetime
from frappe.utils.password import get_decrypted_password, get_encryption_key, passlibctx

from cloudy_core import audit, ratelimit
from cloudy_core.api.router import ApiError
from cloudy_core.settings import get_settings

GRANT_SECONDS = 12 * 3600
PASSWORD_ATTEMPTS = (10, 15 * 60)  # per link and client address
PUBLIC_PATH = "/s/"


def _modules() -> dict:
	return {
		k: v[-1] if isinstance(v, list) else v
		for k, v in (frappe.get_hooks("cloudy_share_targets") or {}).items()
	}


def target(target_type: str):
	path = _modules().get(target_type)
	if not path:
		raise ApiError(
			400,
			"validation_error",
			"Invalid request",
			errors=[{"field": "target_type", "message": "unknown"}],
		)
	return frappe.get_module(path)


def _hash(token: str) -> str:
	return hashlib.sha256(token.encode()).hexdigest()


def _view(row, token: str | None = None) -> dict:
	expired = bool(row.expires_at and get_datetime(row.expires_at) <= now_datetime())
	return {
		"id": row.name,
		"target_type": row.target_type,
		"target_id": row.target_id,
		"title": row.title,
		"url": PUBLIC_PATH + token if token else None,
		"expires_at": row.expires_at,
		"password": bool(row.password_hash),
		"allow_download": bool(row.allow_download),
		"status": "revoked" if row.revoked_at else "expired" if expired else "active",
		"created_at": row.creation,
		"last_access_at": row.last_access_at,
		"visits": cint(row.access_count),
	}


def _token_of(row) -> str | None:
	try:
		return get_decrypted_password("Cloudy Share Link", row.name, "token", raise_exception=False)
	except Exception:
		return None


def _check_expiry(expires_at):
	settings = get_settings()
	limit = cint(settings.share_link_max_days)
	if expires_at:
		expires_at = get_datetime(expires_at)
		if expires_at <= now_datetime():
			raise ApiError(
				400,
				"validation_error",
				"Invalid request",
				errors=[{"field": "expires_at", "message": "in the past"}],
			)
	if limit and (not expires_at or expires_at > add_days(now_datetime(), limit)):
		raise ApiError(
			409, "link_too_long", f"Links on this server last at most {limit} days", max_days=limit
		)
	return expires_at


def create(
	owner: str,
	target_type: str,
	target_id: str,
	expires_at=None,
	password: str | None = None,
	allow_download: bool = True,
) -> dict:
	if not cint(get_settings().share_links_enabled):
		raise ApiError(403, "share_links_disabled", "Share links are switched off on this server")
	described = target(target_type).describe(owner, target_id)
	expires_at = _check_expiry(expires_at)
	token = secrets.token_urlsafe(24)
	doc = frappe.get_doc(
		{
			"doctype": "Cloudy Share Link",
			"owner_user": owner,
			"app": described["app"],
			"target_type": target_type,
			"target_id": target_id,
			"title": described["title"][:140],
			"token_hash": _hash(token),
			"token": token,
			"expires_at": expires_at,
			"password_hash": passlibctx.hash(password) if password else None,
			"allow_download": int(bool(allow_download)),
		}
	).insert(ignore_permissions=True)
	audit.record(
		"share_link.created", subject=owner, link=doc.name, target_type=target_type, password=bool(password)
	)
	return _view(doc, token)


def list_for(owner: str, target_type: str | None = None, target_id: str | None = None) -> list[dict]:
	filters = {"owner_user": owner}
	if target_type and target_id:
		filters.update(target_type=target_type, target_id=target_id)
	rows = frappe.get_all(
		"Cloudy Share Link", filters=filters, fields=["*"], order_by="creation desc", limit=500
	)
	return [_view(r, _token_of(r) if not r.revoked_at else None) for r in rows]


def _owned(owner: str, link_id: str):
	row = frappe.db.get_value("Cloudy Share Link", {"name": link_id, "owner_user": owner}, "*", as_dict=True)
	if not row:
		raise ApiError(404, "not_found", "Not found")
	return row


def update(owner: str, link_id: str, changes: dict) -> dict:
	row = _owned(owner, link_id)
	if row.revoked_at:
		raise ApiError(409, "link_revoked", "This link was revoked")
	values = {}
	if "expires_at" in changes:
		values["expires_at"] = _check_expiry(changes["expires_at"])
	if changes.get("password"):
		values["password_hash"] = passlibctx.hash(changes["password"])
	elif changes.get("clear_password"):
		values["password_hash"] = None
	if "allow_download" in changes:
		values["allow_download"] = int(bool(changes["allow_download"]))
	if values:
		frappe.db.set_value("Cloudy Share Link", link_id, values)
		audit.record("share_link.changed", subject=owner, link=link_id, fields=sorted(values))
	return _view(frappe.db.get_value("Cloudy Share Link", link_id, "*", as_dict=True), _token_of(row))


def revoke(owner: str, link_id: str) -> None:
	row = _owned(owner, link_id)
	if not row.revoked_at:
		frappe.db.set_value("Cloudy Share Link", link_id, "revoked_at", now_datetime())
		audit.record("share_link.revoked", subject=owner, link=link_id)


def revoke_for_target(target_type: str, target_id: str, reason: str) -> int:
	"""Called by apps when the shared item is deleted (the link would otherwise point at nothing)."""
	names = frappe.get_all(
		"Cloudy Share Link",
		filters={"target_type": target_type, "target_id": target_id, "revoked_at": ["is", "not set"]},
		pluck="name",
	)
	for name in names:
		frappe.db.set_value("Cloudy Share Link", name, "revoked_at", now_datetime())
		audit.record("share_link.revoked", link=name, reason=reason)
	return len(names)


# --- public side ----------------------------------------------------------------------------------------


def _grant(link_id: str) -> tuple[str, int]:
	exp = int(time.time()) + GRANT_SECONDS
	body = base64.urlsafe_b64encode(json.dumps({"l": link_id, "e": exp}).encode()).decode().rstrip("=")
	mac = hmac.new(get_encryption_key().encode(), f"share-grant:{body}".encode(), hashlib.sha256).hexdigest()[
		:40
	]
	return f"{body}.{mac}", exp


def _grant_valid(grant: str | None, link_id: str) -> bool:
	if not grant or "." not in grant or len(grant) > 300:
		return False
	body, mac = grant.rsplit(".", 1)
	good = hmac.new(
		get_encryption_key().encode(), f"share-grant:{body}".encode(), hashlib.sha256
	).hexdigest()[:40]
	if not hmac.compare_digest(mac, good):
		return False
	try:
		data = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
	except ValueError:
		return False
	return data.get("l") == link_id and int(data.get("e", 0)) > time.time()


def find(token: str):
	"""The link of a token, or 404 (unknown) / 410 (revoked, expired, owner gone)."""
	if not isinstance(token, str) or not 20 <= len(token) <= 64:
		raise ApiError(404, "not_found", "Not found")
	row = frappe.db.get_value("Cloudy Share Link", {"token_hash": _hash(token)}, "*", as_dict=True)
	if not row:
		raise ApiError(404, "not_found", "Not found")
	if not active(row):
		raise ApiError(410, "link_unavailable", "This link is no longer available")
	return row


def active(row) -> bool:
	from cloudy_core.identity import accounts

	if row.revoked_at or (row.expires_at and get_datetime(row.expires_at) <= now_datetime()):
		return False
	if not cint(get_settings().share_links_enabled):
		return False
	return accounts.can_sign_in(row.owner_user)


def open_link(token: str, grant: str | None):
	"""Resolve a link for a public request; afterwards the request issues link-bound URLs."""
	row = find(token)
	if row.password_hash and not _grant_valid(grant, row.name):
		raise ApiError(401, "password_required", "This link is protected by a password")
	frappe.local.cloudy_share = row
	frappe.db.sql(
		"update `tabCloudy Share Link` set access_count = access_count + 1, last_access_at = %s where name = %s",
		(now_datetime(), row.name),
	)
	return row


def unlock(token: str, password: str, client: str | None) -> dict:
	row = find(token)
	if not row.password_hash:
		return {"grant": None, "expires_at": None}
	try:
		ratelimit.hit("share-password", f"{row.name}:{client}", *PASSWORD_ATTEMPTS)
	except ratelimit.RateLimited as e:
		audit.record("share_link.password_blocked", "denied", link=row.name)
		raise ApiError(
			429, "too_many_attempts", "Too many attempts, try again later", retry_after=e.retry_after
		) from None
	if not passlibctx.verify(password or "", row.password_hash):
		audit.record("share_link.password_failed", "failure", link=row.name)
		raise ApiError(403, "wrong_password", "Wrong password")
	grant, exp = _grant(row.name)
	return {"grant": grant, "expires_at": exp}


def current():
	"""The link of the current public request, if any."""
	return getattr(frappe.local, "cloudy_share", None)


def covers(link_id: str, ref_id: str, user: str) -> bool:
	"""Transfer's re-check for a link-bound URL: the link is active and the reference is inside it."""
	row = frappe.db.get_value("Cloudy Share Link", link_id, "*", as_dict=True)
	if not row or row.owner_user != user or not active(row):
		return False
	return bool(target(row.target_type).covers(row, ref_id))
