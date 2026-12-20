"""Devices: a browser or app an account signed in from.

A browser keeps its device identity in an HTTP-only cookie (`cloudy_device`: device id and a random
secret, stored hashed). Signing in again from the same browser reuses the device instead of creating a
new one. Each device holds at most one session. The request guard checks the device on every request,
so revoking a device cuts off its session immediately, even if the session record survived.
Mobile and desktop apps (later milestones) register as their own device kinds; their credentials will
be bound to the device record in the same way.
"""

from __future__ import annotations

import re

import frappe
from frappe.utils import now_datetime

from cloudy_core import audit, net
from cloudy_core.api.schema import UUID
from cloudy_core.identity import tokens

COOKIE = "cloudy_device"
COOKIE_MAX_AGE = 400 * 24 * 3600
KINDS = ("browser", "mobile", "desktop", "cli")
_COOKIE_VALUE = re.compile(r"^([0-9a-f-]{36})\.([A-Za-z0-9_-]{43})$")


def describe_user_agent(ua: str) -> tuple[str, str]:
	"""A readable (label, platform) from a User-Agent string; good enough for a device list."""
	ua = ua or ""
	browser = next(
		(
			name
			for token, name in (
				("Edg/", "Edge"),
				("Firefox/", "Firefox"),
				("Chrome/", "Chrome"),
				("Safari/", "Safari"),
				("curl/", "curl"),
				("python-requests", "Python"),
			)
			if token in ua
		),
		"Browser",
	)
	platform = next(
		(
			name
			for token, name in (
				("iPhone", "iOS"),
				("iPad", "iPadOS"),
				("Android", "Android"),
				("Mac OS X", "macOS"),
				("Windows", "Windows"),
				("Linux", "Linux"),
			)
			if token in ua
		),
		"",
	)
	return (f"{browser} on {platform}" if platform else browser), platform


def _from_cookie(user: str):
	request = getattr(frappe.local, "request", None)
	raw = request.cookies.get(COOKIE) if request is not None else None
	match = _COOKIE_VALUE.match(raw or "")
	if not match:
		return None
	device_id, secret = match.groups()
	row = frappe.db.get_value(
		"Cloudy Device", device_id, ["name", "user", "status", "secret_hash"], as_dict=True
	)
	if (
		row
		and row.user == user
		and row.status == "active"
		and row.secret_hash
		and tokens.same(row.secret_hash, tokens.hash_token(secret))
	):
		return frappe.get_doc("Cloudy Device", device_id)
	return None


def bind(user: str, info: dict | None) -> tuple:
	"""Return (device, cookie value or None) for a sign-in: the browser's device or a new one."""
	info = info or {}
	device = _from_cookie(user) if info.get("kind", "browser") == "browser" else None
	if device:
		return device, None
	ua = net.user_agent()
	label, platform = describe_user_agent(ua)
	secret = tokens.new_token()
	device = frappe.get_doc(
		{
			"doctype": "Cloudy Device",
			"user": user,
			"label": (info.get("name") or label)[:80],
			"kind": info.get("kind") or "browser",
			"platform": (info.get("platform") or platform)[:40],
			"user_agent": ua,
			"status": "active",
			"secret_hash": tokens.hash_token(secret),
			"last_seen_at": now_datetime(),
			"last_ip": net.client_ip(),
		}
	).insert(ignore_permissions=True)
	return device, f"{device.name}.{secret}"


def register_app(user: str, label: str, client_id: str, family: str, kind: str = "mobile") -> str:
	"""A device for a native app grant (OAuth); its "session" is the refresh-token family."""
	doc = frappe.get_doc(
		{
			"doctype": "Cloudy Device",
			"user": user,
			"label": (label or "App")[:80],
			"kind": kind if kind in ("mobile", "desktop") else "mobile",
			"platform": client_id[:40],
			"user_agent": net.user_agent(),
			"status": "active",
			"session_hash": f"app:{family}",
			"last_seen_at": now_datetime(),
			"last_ip": net.client_ip(),
		}
	).insert(ignore_permissions=True)
	return doc.name


def set_cookie(value: str) -> None:
	frappe.local.cookie_manager.set_cookie(COOKIE, value, max_age=COOKIE_MAX_AGE, httponly=True)


def view(doc, current_device: str | None, active_sessions: set[str]) -> dict:
	return {
		"id": doc.name,
		"name": doc.label,
		"kind": doc.kind,
		"platform": doc.platform or None,
		"status": doc.status,
		"current": doc.name == current_device,
		"signed_in": bool(
			doc.session_hash
			and (
				doc.session_hash in active_sessions
				or (doc.session_hash.startswith("app:") and doc.status == "active")
			)
		),
		"created_at": doc.creation,
		"last_seen_at": doc.last_seen_at,
		"last_ip": doc.last_ip,
		"revoked_at": doc.revoked_at,
	}


def list_for(user: str) -> list:
	return frappe.get_all(
		"Cloudy Device",
		filters={"user": user},
		fields=[
			"name",
			"label",
			"kind",
			"platform",
			"status",
			"session_hash",
			"creation",
			"last_seen_at",
			"last_ip",
			"revoked_at",
		],
		order_by="status asc, last_seen_at desc",
		limit=500,
	)


def get_owned(user: str, device_id: str):
	if not isinstance(device_id, str) or not UUID.match(device_id):
		return None
	if frappe.db.get_value("Cloudy Device", device_id, "user") != user:
		return None
	return frappe.get_doc("Cloudy Device", device_id)


def revoke(doc, reason: str) -> bool:
	"""Revoke a device and drop its session. Returns False if it was already revoked."""
	from cloudy_core.identity import sessions

	if doc.status == "revoked":
		return False
	session_hash = doc.session_hash
	doc.db_set(
		{
			"status": "revoked",
			"revoked_at": now_datetime(),
			"revoked_reason": reason[:80],
			"session_hash": None,
		},
		update_modified=False,
	)
	if session_hash and session_hash.startswith("app:"):  # a native app: its tokens end with the device
		frappe.db.sql(
			"update `tabCloudy App Token` set revoked_at = %s where device = %s and revoked_at is null",
			(now_datetime(), doc.name),
		)
	elif session_hash:
		sessions.drop(session_hash)
	from cloudy_core.storage.engine import revoke_uploads

	revoke_uploads(doc.user, device=doc.name, reason="device_revoked")
	from cloudy_core import push

	push.unregister(doc.name)  # no more lock-screen alerts for a revoked device
	audit.record("device.revoked", subject=doc.user, device=doc.name, reason=reason)
	return True
