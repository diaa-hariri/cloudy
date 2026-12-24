"""Server-side boundary between Cloudy and the generic Frappe surface.

Runs on every request that reaches Frappe (`before_request`):
1. Requests carrying an Authorization header are refused (Frappe's key/token authentication would
   bypass sign-in policy), except Cloudy's own OAuth access tokens on the Cloudy API dispatcher.
2. A signed-in session must still be valid (account enabled, device active, epoch current); if not,
   it is deleted and the request continues as a guest or is refused.
3. Frappe's legacy `cmd` parameter (query, form or JSON body) names a function that Frappe runs INSTEAD of
   the requested path. It is refused on the Cloudy API for everyone, administrators included, and on every
   other path for everyone who is not a System Manager: otherwise the path policy below means nothing.
4. Path policy for everyone who is not a System Manager (Frappe's break-glass administrator, who
   must also have enrolled 2FA when `admin_two_factor_required` is set):
   - only the Cloudy API dispatcher is reachable under /api/ (no generic Frappe API),
   - Desk (/desk, /app) redirects to the launcher (signed in) or the emergency admin sign-in (guest),
   - Frappe website pages (/login, /me, ...) redirect to their Cloudy pages or answer 404.
Redirect targets are pages the edge serves itself, so a redirect can never loop.

Frappe's own sign-in paths (`/api/method/login`, login via token, key or social login,
impersonation) are refused by the `before_login` and `on_session_creation` hooks, `cmd=login` already by 3:
Cloudy's sign-in endpoint is the only way to obtain a session, so its 2FA and throttling always apply.
"""

from __future__ import annotations

import uuid
from urllib.parse import quote

import frappe
from frappe.auth import clear_cookies
from frappe.sessions import hash_sid
from werkzeug.exceptions import HTTPException
from werkzeug.utils import redirect
from werkzeug.wrappers import Response

from cloudy_core import audit
from cloudy_core.api.router import problem
from cloudy_core.identity import sessions

DISPATCH = "/api/method/cloudy_core.api.v1.dispatch"
# Frappe's socket.io server asks this method who a connecting socket belongs to (its own request, carrying
# the browser's session cookie and the shared socket secret). Allowed only with that secret.
SOCKET_USER_INFO = "/api/method/frappe.realtime.get_user_info"
DESK_PREFIXES = ("/desk", "/app")
EMERGENCY_SIGN_IN = "/admin/emergency"
WEBSITE_REDIRECTS = {
	"/login": "/signin",
	"/logout": "/signin",
	"/update-password": "/recover",
	"/me": "/account",
}
NOT_FOUND_PAGE = (
	"<!doctype html><html lang=en><meta charset=utf-8><meta name=viewport content='width=device-width'>"
	"<title>Not found · Cloudy</title><body style='font-family:system-ui;margin:4rem auto;max-width:32rem'>"
	"<h1>Not found</h1><p>This page doesn't exist. <a href='/'>Go to Cloudy</a></p></body></html>"
)


class Stop(HTTPException):
	"""Ends request processing with a prepared response (Frappe returns it unchanged)."""

	def __init__(self, response: Response):
		super().__init__(response=response)


def _problem(status: int, code: str, title: str, **extra) -> Stop:
	return Stop(problem(status, code, title, request_id=uuid.uuid4().hex, **extra))


def _redirect(location: str) -> Stop:
	response = redirect(location, 302)
	response.headers["Cache-Control"] = "no-store"
	return Stop(response)


def _is_desk(path: str) -> bool:
	return any(path == prefix or path.startswith(prefix + "/") for prefix in DESK_PREFIXES)


def before_request():
	request = frappe.request
	if request is None or request.method == "OPTIONS":
		return
	path = request.path

	authorization = request.headers.get("Authorization")
	if authorization:
		# Only Cloudy access tokens of native apps, only for the Cloudy API (cloudy_core.identity.oauth).
		if not (path == DISPATCH and authorization.startswith("Bearer cat_")):
			raise _problem(401, "unsupported_authentication", "This authentication method is not accepted")

	user = frappe.session.user
	if user and user != "Guest":
		reason = sessions.problem_with_current(user)
		if reason:
			_end_current_session(user, reason)
			if path.startswith("/api/"):
				raise _problem(401, "session_ended", "Your session has ended", reason=reason)
			user = "Guest"
		elif device := frappe.session.data.get("cloudy_device"):
			sessions.touch(device)

	system_manager = user not in (None, "", "Guest") and "System Manager" in frappe.get_roles(user)
	# Frappe looks at `cmd` before it looks at the path (frappe.app.application).
	if (frappe.local.form_dict or {}).get("cmd") and (path == DISPATCH or not system_manager):
		raise _problem(404, "not_found", "Not found")
	if path == DISPATCH:
		return
	if path == SOCKET_USER_INFO and _socket_server():
		return
	if system_manager:
		from cloudy_core.api.router import admin_needs_two_factor

		if not admin_needs_two_factor(user):
			return
		# Desk and the generic API stay closed until the administrator has enrolled 2FA.
		if path.startswith("/api/"):
			raise _problem(403, "two_factor_required", "Administrators must enable two-factor authentication")
		raise _redirect("/account/security")
	if path.startswith("/api/"):
		raise _problem(404, "not_found", "Not found")
	if _is_desk(path):
		if user in (None, "", "Guest"):
			raise _redirect(f"{EMERGENCY_SIGN_IN}?next={quote(path, safe='/')}")
		raise _redirect("/")
	if path in WEBSITE_REDIRECTS:
		raise _redirect(WEBSITE_REDIRECTS[path])
	response = Response(NOT_FOUND_PAGE, status=404, mimetype="text/html")
	response.headers["Cache-Control"] = "no-store"
	raise Stop(response)


def _socket_server() -> bool:
	import hmac

	from frappe.realtime import get_socketio_secret

	provided = frappe.get_request_header("X-Frappe-Socket-Secret") or ""
	trusted = get_socketio_secret() or ""
	return bool(provided and trusted) and hmac.compare_digest(trusted.encode(), provided.encode())


def _end_current_session(user: str, reason: str) -> None:
	data = frappe.session.data or {}
	session_hash = hash_sid(frappe.session.sid)
	sessions.drop(session_hash)
	if device := data.get("cloudy_device"):
		frappe.db.sql(
			"update `tabCloudy Device` set session_hash = null where name = %s and session_hash = %s",
			(device, session_hash),
		)
	audit.record("session.ended", "denied", actor=user, subject=user, reason=reason, device=device)
	audit.flush()
	frappe.db.commit()
	clear_cookies()
	frappe.set_user("Guest")


def after_request(response=None, request=None):
	"""Errors Frappe raises before Cloudy code runs (CSRF check, refused sign-in, malformed body)
	become problem+json for everyone but System Managers, whose Desk needs Frappe's own format."""
	if response is None or request is None or not request.path.startswith("/api/"):
		return
	if "X-Request-Id" in response.headers or response.status_code < 400:
		return
	user = getattr(getattr(frappe.local, "session", None), "user", None)
	desk_user = user not in (None, "", "Guest") and "System Manager" in frappe.get_roles(user)
	if desk_user and request.path != DISPATCH:
		return
	exc_type = (getattr(frappe.local, "response", None) or {}).get("exc_type")
	if exc_type == "CSRFTokenError":
		replacement = problem(403, "csrf_token_invalid", "Missing or invalid CSRF token")
	elif response.status_code in (401, 403) or exc_type == "AuthenticationError":
		replacement = problem(401, "authentication_required", "Authentication required")
	elif response.status_code == 404:
		replacement = problem(404, "not_found", "Not found")
	elif response.status_code < 500:
		replacement = problem(400, "bad_request", "Bad request")
	else:
		replacement = problem(500, "internal_error", "Internal server error")
	response.set_data(replacement.get_data())
	response.status_code = replacement.status_code
	response.headers["Content-Type"] = "application/problem+json"
	response.headers["Cache-Control"] = "no-store"
	response.headers["X-Request-Id"] = uuid.uuid4().hex


def refuse_native_login(login_manager=None):
	"""`before_login` hook: Frappe's password sign-in is disabled; Cloudy's endpoint is the only one."""
	audit.record("auth.native_login_refused", "denied", actor="Guest")
	audit.flush()
	frappe.db.commit()
	raise frappe.AuthenticationError


def on_session_creation(login_manager=None):
	"""Refuse any session that Cloudy's sign-in did not create (token/key/social login, impersonation)."""
	user = frappe.session.user
	if user in (None, "", "Guest") or frappe.flags.cloudy_session_creation:
		return
	sessions.drop(hash_sid(frappe.session.sid))
	audit.record("auth.native_session_refused", "denied", actor=user, subject=user)
	audit.flush()
	frappe.db.commit()
	raise frappe.AuthenticationError
