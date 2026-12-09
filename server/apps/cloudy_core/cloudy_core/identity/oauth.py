"""OAuth 2.0 for native apps: authorization code with PKCE (S256 only) for public clients (RFC 6749,
7636, 8252), rotating refresh tokens with reuse detection, revocation (RFC 7009).

- Consent happens in the web app behind a normal Cloudy session, so sign-in policy and 2FA apply.
- Each grant creates a Cloudy Device (kind "app"): the device list, revocation, "sign out everywhere",
  password changes (session epoch) and administrators' device sign-out apply to apps as to browsers.
- Codes (60 s), access tokens (1 h) and refresh tokens (30 days, single use) are random and stored as
  SHA-256 hashes only. Reusing a refresh token signs the device out (the token was copied).
- Access tokens authenticate through Frappe's `auth_hooks` with `Authorization: Bearer cat_...`;
  Cloudy's guard admits that header only for its API dispatcher. Frappe itself is not modified."""

from __future__ import annotations

import base64
import hashlib
import ipaddress
import re
import secrets
import uuid
from urllib.parse import urlencode, urlsplit, urlunsplit

import frappe
from frappe.utils import add_to_date, cint, get_datetime, now_datetime

from cloudy_core import audit

ACCESS_PREFIX, REFRESH_PREFIX = "cat_", "crt_"
CODE_SECONDS, ACCESS_SECONDS, REFRESH_DAYS = 60, 3600, 30
CHALLENGE = re.compile(r"^[A-Za-z0-9_-]{43,128}$")
VERIFIER = re.compile(r"^[A-Za-z0-9._~-]{43,128}$")
DEFAULT_CLIENT = {
	"name": "cloudy-apple",
	"title": "Cloudy for iPhone, iPad and Mac",
	"redirect_uris": "cloudy://oauth/callback\nhttp://127.0.0.1/oauth/callback",
}


class OAuthError(Exception):
	"""An RFC 6749 error answer: {"error": code, "error_description": text}."""

	def __init__(self, code: str, description: str, status: int = 400):
		super().__init__(description)
		self.code, self.description, self.status = code, description, status


def _hash(token: str) -> str:
	return hashlib.sha256(token.encode()).hexdigest()


def ensure_default_client() -> None:
	if not frappe.db.exists("Cloudy OAuth Client", DEFAULT_CLIENT["name"]):
		frappe.get_doc(
			{
				"doctype": "Cloudy OAuth Client",
				"enabled": 1,
				**{k: v for k, v in DEFAULT_CLIENT.items() if k != "name"},
			}
		).insert(ignore_permissions=True, set_name=DEFAULT_CLIENT["name"])


def client(client_id: str):
	row = frappe.db.get_value(
		"Cloudy OAuth Client", client_id or "", ["name", "title", "redirect_uris", "enabled"], as_dict=True
	)
	if not row or not row.enabled:
		raise OAuthError("invalid_client", "Unknown or disabled client", 401)
	return row


def _loopback(host: str | None) -> bool:
	try:
		return bool(host) and ipaddress.ip_address(host).is_loopback
	except ValueError:
		return False


def redirect_allowed(c, redirect_uri: str) -> bool:
	"""Exact match, or a loopback redirect that differs only in its port (RFC 8252 §7.3)."""
	if not redirect_uri or len(redirect_uri) > 500:
		return False
	allowed = [u.strip() for u in (c.redirect_uris or "").splitlines() if u.strip()]
	if redirect_uri in allowed:
		return True
	got = urlsplit(redirect_uri)
	if got.scheme != "http" or not _loopback(got.hostname):
		return False
	for a in allowed:
		want = urlsplit(a)
		if (
			want.scheme == "http"
			and _loopback(want.hostname)
			and want.hostname == got.hostname
			and want.path == got.path
		):
			return not got.query and not got.fragment
	return False


def check_request(client_id: str, redirect_uri: str, challenge: str, method: str):
	c = client(client_id)
	if not redirect_allowed(c, redirect_uri):
		raise OAuthError("invalid_request", "This redirect URI is not registered for the client")
	if method != "S256" or not CHALLENGE.match(challenge or ""):
		raise OAuthError("invalid_request", "PKCE with code_challenge_method S256 is required")
	return c


def authorize(
	user: str,
	client_id: str,
	redirect_uri: str,
	challenge: str,
	method: str,
	state: str | None,
	device_name: str | None,
) -> str:
	"""After consent: a single-use code bound to the client, redirect URI and PKCE challenge."""
	from cloudy_core.identity import accounts

	check_request(client_id, redirect_uri, challenge, method)
	if not accounts.can_sign_in(user):
		raise OAuthError("access_denied", "This account cannot sign in", 403)
	code = secrets.token_urlsafe(32)
	_insert(
		"code",
		code,
		user,
		client_id,
		CODE_SECONDS,
		code_challenge=challenge,
		redirect_uri=redirect_uri,
		device_name=(device_name or "")[:80],
	)
	audit.record("oauth.authorized", subject=user, client=client_id)
	query = {"code": code, **({"state": state} if state else {})}
	parts = urlsplit(redirect_uri)
	return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(query), ""))


def _insert(kind, token, user, client_id, seconds, **values):
	frappe.get_doc(
		{
			"doctype": "Cloudy App Token",
			"kind": kind,
			"token_hash": _hash(token),
			"user": user,
			"client_id": client_id,
			"expires_at": add_to_date(now_datetime(), seconds=seconds),
			**values,
		}
	).insert(ignore_permissions=True)


def _lookup(token: str, kind: str, lock: bool = False):
	rows = frappe.db.sql(
		f"select * from `tabCloudy App Token` where token_hash = %s and kind = %s {'for update' if lock else ''}",
		(_hash(token or ""), kind),
		as_dict=True,
	)
	return rows[0] if rows else None


def _issue(user: str, client_id: str, device: str, family: str, epoch: int) -> dict:
	access = ACCESS_PREFIX + secrets.token_urlsafe(32)
	refresh = REFRESH_PREFIX + secrets.token_urlsafe(48)
	common = {"device": device, "family": family, "epoch": epoch}
	_insert("access", access, user, client_id, ACCESS_SECONDS, **common)
	_insert("refresh", refresh, user, client_id, REFRESH_DAYS * 86400, **common)
	return {
		"access_token": access,
		"token_type": "Bearer",
		"expires_in": ACCESS_SECONDS,
		"refresh_token": refresh,
		"device_id": device,
	}


def _revoke_family(family: str) -> None:
	frappe.db.sql(
		"update `tabCloudy App Token` set revoked_at = %s where family = %s and revoked_at is null",
		(now_datetime(), family),
	)


def exchange_code(client_id: str, code: str, redirect_uri: str, verifier: str) -> dict:
	from cloudy_core.identity import accounts, devices

	client(client_id)
	row = _lookup(code, "code", lock=True)
	if not row or row.client_id != client_id:
		raise OAuthError("invalid_grant", "Invalid authorization code")
	if row.used_at:  # a code used twice: whatever it produced is no longer trusted
		if row.family:
			_revoke_device_of_family(row.family, "code_reuse")
		raise OAuthError("invalid_grant", "Invalid authorization code")
	if get_datetime(row.expires_at) <= now_datetime() or row.redirect_uri != redirect_uri:
		raise OAuthError("invalid_grant", "Invalid authorization code")
	if not VERIFIER.match(verifier or ""):
		raise OAuthError("invalid_grant", "Invalid code_verifier")
	digest = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
	if not secrets.compare_digest(digest, row.code_challenge or ""):
		raise OAuthError("invalid_grant", "Invalid code_verifier")
	if not accounts.can_sign_in(row.user):
		raise OAuthError("invalid_grant", "This account cannot sign in")
	family = str(uuid.uuid4())
	device = devices.register_app(row.user, row.device_name or client(client_id).title, client_id, family)
	frappe.db.set_value(
		"Cloudy App Token", row.name, {"used_at": now_datetime(), "family": family}, update_modified=False
	)
	epoch = cint(accounts.get_account(row.user).session_epoch)
	audit.record("oauth.tokens_issued", subject=row.user, client=client_id, device=device)
	return _issue(row.user, client_id, device, family, epoch)


def _revoke_device_of_family(family: str, reason: str) -> None:
	from cloudy_core.identity import devices

	_revoke_family(family)
	device = frappe.db.get_value("Cloudy App Token", {"family": family}, "device")
	if device and frappe.db.exists("Cloudy Device", device):
		devices.revoke(frappe.get_doc("Cloudy Device", device), reason=reason)


def _live(row, epoch_check: bool = True) -> bool:
	from cloudy_core.identity import accounts

	if not row or row.revoked_at or get_datetime(row.expires_at) <= now_datetime():
		return False
	if frappe.db.get_value("Cloudy Device", row.device, "status") != "active" or not accounts.can_sign_in(
		row.user
	):
		return False
	return not epoch_check or cint(accounts.get_account(row.user).session_epoch) == cint(row.epoch)


def refresh(client_id: str, token: str) -> dict:
	client(client_id)
	row = _lookup(token, "refresh", lock=True)
	if not row or row.client_id != client_id:
		raise OAuthError("invalid_grant", "Invalid refresh token")
	if row.used_at:  # replayed: the token was copied; sign the device out
		_revoke_device_of_family(row.family, "refresh_reuse")
		audit.record("oauth.refresh_reuse", "denied", subject=row.user, device=row.device)
		raise OAuthError("invalid_grant", "Invalid refresh token")
	if not _live(row):
		raise OAuthError("invalid_grant", "Invalid refresh token")
	frappe.db.set_value("Cloudy App Token", row.name, "used_at", now_datetime(), update_modified=False)
	return _issue(row.user, client_id, row.device, row.family, cint(row.epoch))


def revoke_token(token: str) -> None:
	"""RFC 7009: signs the app's device out; unknown tokens are ignored."""
	kind = "access" if (token or "").startswith(ACCESS_PREFIX) else "refresh"
	row = _lookup(token, kind)
	if row and row.family:
		_revoke_device_of_family(row.family, "app_signed_out")
		audit.record("oauth.revoked", subject=row.user, device=row.device)


def authenticate_request() -> None:
	"""Frappe `auth_hooks`: a valid Cloudy access token signs the request in as its user and device."""
	header = frappe.get_request_header("Authorization", "") or ""
	if not header.startswith("Bearer " + ACCESS_PREFIX):
		return
	row = _lookup(header[7:].strip(), "access")
	if not _live(row):
		return  # Frappe then answers 401 for a request whose Authorization did not authenticate
	frappe.set_user(row.user)
	frappe.session.data = frappe._dict(
		cloudy_device=row.device, cloudy_epoch=cint(row.epoch), cloudy_app_family=row.family
	)
	frappe.local.cloudy_app_token = row
	from cloudy_core.identity import sessions

	sessions.touch(row.device)


def carry_current(epoch: int) -> bool:
	"""Moves the current app request's token family to `epoch`: "every session except this one" then keeps
	this app signed in, as it keeps the current browser session. False when the request is not an app's."""
	row = getattr(frappe.local, "cloudy_app_token", None)
	if not row:
		return False
	frappe.db.sql(
		"update `tabCloudy App Token` set epoch = %s where family = %s and revoked_at is null",
		(epoch, row.family),
	)
	frappe.session.data.cloudy_epoch = epoch
	return True


def link_session_marker() -> str | None:
	"""For link binding: the token family of an app request ('app:<family>'), else None."""
	row = getattr(frappe.local, "cloudy_app_token", None)
	return f"app:{row.family}" if row else None


def family_live(family: str) -> bool:
	return bool(
		frappe.db.sql(
			"""select 1 from `tabCloudy App Token` where family = %s and kind = 'refresh' and used_at is null
			and revoked_at is null and expires_at > %s limit 1""",
			(family, now_datetime()),
		)
	)


def purge_expired() -> None:
	frappe.db.sql(
		"delete from `tabCloudy App Token` where expires_at < %s", add_to_date(now_datetime(), days=-7)
	)
	frappe.db.commit()
