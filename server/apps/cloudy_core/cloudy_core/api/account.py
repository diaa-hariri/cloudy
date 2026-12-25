"""The signed-in user's own account: profile, preferences, password, two-factor and devices."""

from __future__ import annotations

import zoneinfo

import frappe

from cloudy_core import audit, notifications, push, translation
from cloudy_core.api.auth import limit
from cloudy_core.api.router import ApiError, ApiRequest, ApiResponse, Route
from cloudy_core.api.schema import BOOLEAN, NAME_FIELD, PASSWORD_FIELD, obj, string
from cloudy_core.identity import accounts, credentials, devices, passwords, sessions, twofactor
from cloudy_core.settings import get_settings

THEMES = ("system", "light", "dark")
START_APPS = ("launcher", "lens", "drive")


def _profile(user: str) -> dict:
	info = frappe.db.get_value("User", user, ["email", "full_name", "language", "time_zone"], as_dict=True)
	account = accounts.get_account(user)
	return {
		"id": account.name,
		"email": info.email,
		"full_name": info.full_name,
		"preferences": {
			"language": info.language,
			"time_zone": info.time_zone,
			"theme": account.theme or "system",
			"start_app": account.start_app or "launcher",
			# Lens: hover previews of videos and Live Photos (on unless turned off).
			"hover_video": account.hover_video is None or bool(account.hover_video),
			"hover_live": account.hover_live is None or bool(account.hover_live),
			# Show what others wrote in the interface's language, where this server translates (D-216).
			"translate": translation.participates(user),
		},
		"translation": translation.enabled(),
		"two_factor": bool(account.two_factor_enabled),
		**accounts.access(user),
	}


def get_profile(request: ApiRequest):
	return _profile(request.user)


def update_profile(request: ApiRequest):
	body = request.body
	user = frappe.get_doc("User", request.user)
	account = accounts.get_account(request.user)
	changed = []
	if "full_name" in body:
		name = body["full_name"].strip()
		if not name:
			raise ApiError(
				400,
				"validation_error",
				"Invalid request",
				errors=[{"field": "full_name", "message": "is required"}],
			)
		user.first_name, user.middle_name, user.last_name = name[:140], None, None
		changed.append("full_name")
	prefs = body.get("preferences") or {}
	if "language" in prefs:
		if not frappe.db.exists("Language", {"name": prefs["language"], "enabled": 1}):
			raise ApiError(
				400,
				"validation_error",
				"Invalid request",
				errors=[{"field": "preferences.language", "message": "is not an available language"}],
			)
		user.language = prefs["language"]
		changed.append("language")
	if "time_zone" in prefs:
		if prefs["time_zone"] not in zoneinfo.available_timezones():
			raise ApiError(
				400,
				"validation_error",
				"Invalid request",
				errors=[{"field": "preferences.time_zone", "message": "is not a known time zone"}],
			)
		user.time_zone = prefs["time_zone"]
		changed.append("time_zone")
	if {"full_name", "language", "time_zone"} & set(changed):
		user.save(ignore_permissions=True)
	for key in ("theme", "start_app", "hover_video", "hover_live"):
		if key in prefs:
			account.set(key, int(prefs[key]) if isinstance(prefs[key], bool) else prefs[key])
			changed.append(key)
	if "translate" in prefs:
		account.translate = "on" if prefs["translate"] else "off"
		changed.append("translate")
	if {"theme", "start_app", "hover_video", "hover_live", "translate"} & set(changed):
		account.save(ignore_permissions=True)
	if changed:
		audit.record("account.profile_updated", subject=request.user, fields=sorted(changed))
	return _profile(request.user)


def change_password(request: ApiRequest):
	limit("password-change", request.user, 10, 3600)
	if not credentials.verify_user(request.user, request.body["current_password"]):
		audit.record("account.password_change", "failure", subject=request.user, reason="wrong_password")
		raise ApiError(403, "wrong_password", "The current password is incorrect")
	info = frappe.db.get_value("User", request.user, ["email", "full_name"], as_dict=True)
	passwords.check(request.body["new_password"], (info.email, info.full_name))
	accounts.set_password(request.user, request.body["new_password"])
	# Other devices sign in again; this one stays signed in.
	sessions.end_all(request.user, reason="password_changed", keep_current=True)
	audit.record("account.password_changed", subject=request.user)
	notifications.notify(request.user, "security.password.changed", link="/account?tab=security")
	return {"status": "password_changed"}


def two_factor_status(request: ApiRequest):
	return {"enabled": twofactor.is_enabled(request.user), "methods": ["totp"]}


def _confirm_password(user: str, password) -> None:
	limit("reauth", user, 10, 3600)
	if not credentials.verify_user(user, password):
		audit.record("account.reauthentication", "failure", subject=user)
		raise ApiError(403, "wrong_password", "The password is incorrect")


def two_factor_setup(request: ApiRequest):
	if twofactor.is_enabled(request.user):
		raise ApiError(409, "two_factor_already_enabled", "Two-factor authentication is already enabled")
	_confirm_password(request.user, request.body["password"])
	return twofactor.begin_enrollment(request.user, get_settings().server_name)


def two_factor_confirm(request: ApiRequest):
	limit("two-factor-confirm", request.user, 10, 600)
	if twofactor.is_enabled(request.user):
		raise ApiError(409, "two_factor_already_enabled", "Two-factor authentication is already enabled")
	if not twofactor.confirm_enrollment(request.user, request.body["code"]):
		raise ApiError(400, "invalid_code", "Incorrect or expired verification code")
	sessions.end_all(request.user, reason="two_factor_enabled", keep_current=True)
	audit.record("two_factor.enabled", subject=request.user)
	notifications.notify(request.user, "security.two_factor.enabled", link="/account?tab=security")
	return {"enabled": True}


def two_factor_disable(request: ApiRequest):
	if not twofactor.is_enabled(request.user):
		raise ApiError(409, "two_factor_not_enabled", "Two-factor authentication is not enabled")
	_confirm_password(request.user, request.body["password"])
	if not twofactor.verify(request.user, request.body["code"]):
		audit.record("two_factor.disable", "failure", subject=request.user, reason="invalid_code")
		raise ApiError(403, "invalid_code", "Incorrect verification code")
	twofactor.disable(request.user)
	audit.record("two_factor.disabled", subject=request.user)
	notifications.notify(request.user, "security.two_factor.disabled", link="/account?tab=security")
	return {"enabled": False}


def list_devices(request: ApiRequest):
	current = frappe.session.data.get("cloudy_device")
	active = sessions.active_hashes(request.user)
	return {"devices": [devices.view(row, current, active) for row in devices.list_for(request.user)]}


def revoke_device(request: ApiRequest):
	doc = devices.get_owned(request.user, request.params["device_id"])
	if doc is None:
		raise ApiError(404, "not_found", "Not found")
	devices.revoke(doc, reason="revoked_by_user")
	return ApiResponse(None, 204)


def _app_device(request: ApiRequest) -> str:
	"""This request's device, when it is a native app's (push is for apps only)."""
	device = frappe.session.data.get("cloudy_device")
	if not device or not getattr(frappe.local, "cloudy_app_token", None):
		raise ApiError(403, "app_only", "Only the Cloudy apps can receive lock-screen alerts")
	return device


def push_status(request: ApiRequest):
	return {"available": push.enabled(), "registered": push.registered(_app_device(request))}


def push_register(request: ApiRequest):
	device = _app_device(request)
	if not push.enabled():
		raise ApiError(409, "push_unavailable", "Lock-screen alerts are not set up on this server")
	if not push.register(request.user, device, request.body["token"], request.body["environment"]):
		raise ApiError(400, "invalid_token", "Invalid push token")
	audit.record("device.push_registered", subject=request.user, device=device)
	return {"available": True, "registered": True}


def push_unregister(request: ApiRequest):
	push.unregister(_app_device(request))
	return ApiResponse(None, 204)


def revoke_all_devices(request: ApiRequest):
	include_current = bool((request.body or {}).get("include_current", False))
	current = frappe.session.data.get("cloudy_device")
	count = 0
	for name in frappe.get_all(
		"Cloudy Device", filters={"user": request.user, "status": "active"}, pluck="name"
	):
		if name == current and not include_current:
			continue
		count += devices.revoke(frappe.get_doc("Cloudy Device", name), reason="revoked_all_by_user")
	sessions.end_all(request.user, reason="devices_revoked", keep_current=not include_current)
	return {"revoked": count, "current_session_kept": not include_current}


def delete_account(request: ApiRequest):
	"""Self-service deletion: the password, and the 2FA code when 2FA is on, confirm it. The account is
	disabled at once (this session ends too) and deleted after the grace period (account_deletion).
	An app confirms instead with an access token from a fresh sign-in on the server's page (OAuth max_age,
	where the sign-in policy and 2FA applied): apps never ask for the password themselves."""
	from cloudy_core import account_deletion
	from cloudy_core.identity import oauth

	if "password" not in (request.body or {}):
		if not getattr(frappe.local, "cloudy_app_token", None):
			raise ApiError(400, "password_required", "Confirm with your password")
		if not oauth.recently_authenticated():
			audit.record("account.reauthentication", "failure", subject=request.user, via="app")
			raise ApiError(403, "reauthentication_required", "Sign in again to confirm it is you")
		audit.record("account.reauthentication", "success", subject=request.user, via="app")
		return ApiResponse(account_deletion.schedule(request.user, request.user), 202)
	_confirm_password(request.user, request.body["password"])
	if twofactor.is_enabled(request.user):
		limit("two-factor-confirm", request.user, 10, 600)
		if not twofactor.verify(request.user, request.body.get("code") or ""):
			raise ApiError(403, "invalid_code", "Incorrect verification code")
	return ApiResponse(account_deletion.schedule(request.user, request.user), 202)


ROUTES = (
	Route("GET", "account", get_profile, summary="Own profile, preferences and access"),
	Route(
		"POST",
		"account/deletion",
		delete_account,
		status=202,
		summary="Delete own account: disabled now, data deleted after the grace period",
		body=obj({"password": PASSWORD_FIELD, "code": string(0, 12)}, ()),
		errors=(
			"wrong_password",
			"invalid_code",
			"password_required",
			"reauthentication_required",
			"last_admin",
			"deletion_already_scheduled",
			"rate_limited",
		),
	),
	Route(
		"PATCH",
		"account",
		update_profile,
		summary="Update own name and preferences",
		body=obj(
			{
				"full_name": NAME_FIELD,
				"preferences": obj(
					{
						"language": string(2, 10),
						"time_zone": string(1, 64),
						"theme": {"type": "string", "enum": list(THEMES)},
						"start_app": {"type": "string", "enum": list(START_APPS)},
						"hover_video": {"type": "boolean"},
						"hover_live": {"type": "boolean"},
						"translate": {"type": "boolean"},
					}
				),
			}
		),
		errors=("validation_error",),
	),
	Route(
		"POST",
		"account/password",
		change_password,
		summary="Change own password; other devices are signed out",
		body=obj(
			{"current_password": PASSWORD_FIELD, "new_password": PASSWORD_FIELD},
			("current_password", "new_password"),
		),
		errors=("wrong_password", "weak_password", "rate_limited"),
	),
	Route("GET", "account/two-factor", two_factor_status, summary="Two-factor status"),
	Route(
		"POST",
		"account/two-factor/setup",
		two_factor_setup,
		summary="Start TOTP enrollment (requires the password)",
		body=obj({"password": PASSWORD_FIELD}, ("password",)),
		errors=("two_factor_already_enabled", "wrong_password", "rate_limited"),
	),
	Route(
		"POST",
		"account/two-factor/confirm",
		two_factor_confirm,
		summary="Finish TOTP enrollment with a code from the authenticator",
		body=obj({"code": string(6, 6, pattern=r"\d{6}")}, ("code",)),
		errors=("invalid_code", "two_factor_already_enabled", "rate_limited"),
	),
	Route(
		"POST",
		"account/two-factor/disable",
		two_factor_disable,
		summary="Turn off two-factor authentication (password and code required)",
		body=obj({"password": PASSWORD_FIELD, "code": string(6, 6, pattern=r"\d{6}")}, ("password", "code")),
		errors=("two_factor_not_enabled", "wrong_password", "invalid_code", "rate_limited"),
	),
	Route("GET", "account/devices", list_devices, summary="Devices of the account"),
	Route(
		"GET",
		"account/devices/current/push",
		push_status,
		summary="Whether this app device receives lock-screen alerts (and whether the server can send them)",
		errors=("app_only",),
	),
	Route(
		"PUT",
		"account/devices/current/push",
		push_register,
		summary="Register this app device's APNs token for lock-screen alerts",
		body=obj(
			{
				"token": string(64, 200, pattern=r"^[0-9a-fA-F]+$"),
				"environment": {"type": "string", "enum": ["development", "production"]},
			},
			("token", "environment"),
		),
		errors=("app_only", "push_unavailable", "invalid_token"),
	),
	Route(
		"DELETE",
		"account/devices/current/push",
		push_unregister,
		status=204,
		summary="Stop lock-screen alerts on this app device",
		errors=("app_only",),
	),
	Route(
		"DELETE",
		"account/devices/{device_id}",
		revoke_device,
		summary="Revoke a device; its session ends immediately",
		status=204,
		errors=("not_found",),
	),
	Route(
		"POST",
		"account/devices/revoke-all",
		revoke_all_devices,
		summary="Revoke every device (except this one unless include_current)",
		body=obj({"include_current": BOOLEAN}),
	),
)
