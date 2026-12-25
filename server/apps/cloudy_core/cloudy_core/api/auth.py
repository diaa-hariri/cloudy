"""Sign-in, sign-out, current session, registration, invitations and password recovery.

Every response that depends on whether an account exists is identical for existing and unknown
addresses (sign-in failures, recovery and registration requests). Rate limits apply per client
address and per account identifier; per-account limits never reveal whether the account exists.
"""

from __future__ import annotations

from datetime import timedelta

import frappe

from cloudy_core import audit, mail, net, ratelimit, translation
from cloudy_core.api.router import ApiError, ApiRequest, ApiResponse, Route
from cloudy_core.api.schema import EMAIL, EMAIL_FIELD, NAME_FIELD, PASSWORD_FIELD, TOKEN_FIELD, obj, string
from cloudy_core.identity import (
	accounts,
	credentials,
	devices,
	invitations,
	passwords,
	sessions,
	tokens,
	twofactor,
)
from cloudy_core.settings import get_settings

DEVICE_FIELD = obj(
	{
		"name": string(1, 80),
		"kind": {"type": "string", "enum": list(devices.KINDS)},
		"platform": string(0, 40),
	},
	description="Optional description of the signing-in device.",
)


def limit(bucket: str, identifier: str | None, max_events: int, window: int) -> None:
	try:
		ratelimit.hit(bucket, identifier, max_events, window)
	except ratelimit.RateLimited as e:
		audit.record("ratelimit.exceeded", "denied", bucket=bucket)
		raise ApiError(
			429,
			"rate_limited",
			"Too many requests",
			headers={"Retry-After": str(e.retry_after)},
			retry_after=e.retry_after,
		) from None


def silently_limited(bucket: str, identifier: str, max_events: int, window: int) -> bool:
	"""Per-address limits that must not reveal anything: True means "do nothing, answer normally"."""
	try:
		ratelimit.hit(bucket, identifier, max_events, window)
		return False
	except ratelimit.RateLimited:
		audit.record("ratelimit.exceeded", "denied", bucket=bucket)
		return True


def _audit_subject(identifier: str) -> str:
	value = identifier.strip().lower()
	return value[:140] if (EMAIL.match(value) or value == "administrator") else "[not an e-mail address]"


# --- session -------------------------------------------------------------------------------------


def session_payload(user: str) -> dict:
	if not user or user == "Guest":
		return {"authenticated": False}
	info = frappe.db.get_value("User", user, ["full_name", "email", "language", "time_zone"], as_dict=True)
	account = accounts.get_account(user)
	return {
		"authenticated": True,
		"user": {
			"id": account.name,
			"email": info.email,
			"full_name": info.full_name,
			"language": info.language,
			"time_zone": info.time_zone,
		},
		**accounts.access(user),
		"two_factor": bool(account.two_factor_enabled),
		# Show what people wrote in the interface's language: the server translates and this person wants it (D-216).
		"translate": translation.enabled() and translation.participates(user),
		"session": sessions.current_view(),
		"csrf_token": frappe.session.data.get("csrf_token"),
		# Realtime events (notifications): the socket.io namespace is the site's name.
		"realtime": {"path": "/socket.io", "namespace": "/" + frappe.local.site},
	}


def current(request: ApiRequest):
	return session_payload(request.user)


def _lockout_check(key: str) -> None:
	settings = get_settings()
	failures, ttl = ratelimit.count("login-failures", key)
	if failures >= int(settings.login_max_failures):
		audit.record("auth.login", "denied", actor="Guest", subject=_audit_subject(key), reason="locked_out")
		raise ApiError(
			429,
			"too_many_attempts",
			"Too many failed attempts. Try again later.",
			headers={"Retry-After": str(max(ttl, 1))},
			retry_after=max(ttl, 1),
		)


def _record_failure(key: str) -> None:
	settings = get_settings()
	window = int(settings.login_lockout_minutes) * 60
	try:
		ratelimit.hit("login-failures", key, 1_000_000, window)
	except ratelimit.RateLimited:
		pass


def _sign_in(user: str, key: str, device_info: dict | None):
	device = sessions.start_retrying(user, device_info)
	ratelimit.reset("login-failures", key)
	audit.record("auth.login", actor=user, subject=user, device=device.name)
	return {"status": "signed_in", **session_payload(user)}


def login(request: ApiRequest):
	body = request.body
	identifier = body["email"]
	key = identifier.strip().lower()
	limit("login-ip", net.client_ip(), 30, 600)
	_lockout_check(key)

	user = credentials.verify(identifier, body["password"])
	reason = None
	if not user:
		reason = "invalid_credentials"
	elif not frappe.db.get_value("User", user, "enabled"):
		reason = "account_disabled"
	elif not accounts.can_sign_in(user):
		reason = "not_a_cloudy_account"
	if reason:
		_record_failure(key)
		audit.record(
			"auth.login", "failure", actor="Guest", subject=_audit_subject(identifier), reason=reason
		)
		# One answer for unknown accounts, wrong passwords and disabled accounts.
		raise ApiError(401, "invalid_credentials", "Incorrect e-mail address or password")

	if twofactor.is_enabled(user):
		challenge = twofactor.create_challenge(user, {"device": body.get("device"), "key": key})
		audit.record("auth.password_verified", actor=user, subject=user, second_factor="totp")
		return ApiResponse(
			{
				"status": "two_factor_required",
				"challenge": challenge,
				"methods": ["totp"],
				"expires_in": twofactor.CHALLENGE_TTL,
			},
			202,
		)
	if twofactor.required_by_frappe_policy(user):
		audit.record("auth.login", "denied", actor=user, subject=user, reason="two_factor_setup_required")
		raise ApiError(
			403,
			"two_factor_setup_required",
			"Two-factor authentication is required but not set up for this account",
		)
	return _sign_in(user, key, body.get("device"))


def login_two_factor(request: ApiRequest):
	limit("login-ip", net.client_ip(), 30, 600)
	raw = request.body["challenge"]
	data = twofactor.read_challenge(raw)
	if not data:
		raise ApiError(401, "challenge_expired", "The sign-in attempt expired. Sign in again.")
	user, key = data["user"], data["context"]["key"]
	_lockout_check(key)
	if not twofactor.verify(user, request.body["code"]):
		remaining = twofactor.record_failed_attempt(raw, data)
		_record_failure(key)
		audit.record("auth.two_factor", "failure", actor=user, subject=user, remaining=remaining)
		raise ApiError(401, "invalid_code", "Incorrect verification code", attempts_remaining=remaining)
	if not twofactor.consume_challenge(raw):
		raise ApiError(401, "challenge_expired", "The sign-in attempt expired. Sign in again.")
	# The account may have been disabled while the code was being entered.
	if not frappe.db.get_value("User", user, "enabled") or not accounts.can_sign_in(user):
		audit.record("auth.two_factor", "failure", actor=user, subject=user, reason="account_disabled")
		raise ApiError(401, "invalid_credentials", "Incorrect e-mail address or password")
	audit.record("auth.two_factor", actor=user, subject=user)
	return _sign_in(user, key, data["context"].get("device"))


def logout(request: ApiRequest):
	sessions.logout()
	return ApiResponse(None, 204)


# --- password recovery and account activation ------------------------------------------------------


def recovery_request(request: ApiRequest):
	limit("recovery-ip", net.client_ip(), 10, 3600)
	email = accounts.normalise_email(request.body["email"])
	if silently_limited("recovery-address", email, 3, 3600):
		return ApiResponse({"status": "requested"}, 202)
	# The request does the same work for every address (no lookup, no token, no mail): the account
	# is resolved in a background job, so response timing does not reveal whether it exists.
	frappe.enqueue(
		"cloudy_core.api.auth.deliver_recovery",
		queue="short",
		email=email,
		request_id=request.request_id,
		enqueue_after_commit=True,
		now=bool(frappe.flags.in_test),
	)
	return ApiResponse({"status": "requested"}, 202)


def deliver_recovery(email: str, request_id: str | None = None):
	"""Background job: issue and send a reset link if the address belongs to an eligible account."""
	user = credentials.resolve_user(email)
	eligible = bool(
		user
		and frappe.db.get_value("User", user, "enabled")
		and accounts.can_sign_in(user)
		and user != "Administrator"
	)
	if eligible:
		ttl = timedelta(minutes=int(get_settings().recovery_ttl_minutes))
		raw = tokens.issue("password_reset", ttl, user=user)
		mail.send(
			email,
			"password_reset",
			link=mail.link("/reset", raw),
			expires=f"in {int(ttl.total_seconds() // 60)} minutes",
		)
	audit.record(
		"recovery.requested",
		actor="Guest",
		subject=email if eligible else None,
		account_found=eligible,
		request=request_id,
	)
	audit.flush()
	frappe.db.commit()


def _token_user(purpose: str, raw, lock: bool = False):
	doc = tokens.lookup(purpose, raw, lock=lock)
	if not doc.user or not frappe.db.get_value("User", doc.user, "enabled"):
		raise tokens.invalid_link()
	return doc


def recovery_check(request: ApiRequest):
	limit("token-ip", net.client_ip(), 60, 600)
	doc = _token_user("password_reset", request.body["token"])
	return {
		"valid": True,
		"email": frappe.db.get_value("User", doc.user, "email"),
		"expires_at": doc.expires_at,
	}


def _complete_password_token(purpose: str, request: ApiRequest, event: str) -> str:
	limit("token-ip", net.client_ip(), 60, 600)
	doc = _token_user(purpose, request.body["token"], lock=True)
	user = doc.user
	info = frappe.db.get_value("User", user, ["email", "full_name"], as_dict=True)
	passwords.check(request.body["password"], (info.email, info.full_name))
	accounts.set_password(user, request.body["password"])
	tokens.mark_used(doc)
	tokens.revoke_pending(user, ("password_reset", "account_activation"))
	# Every existing session ends: whoever had access before the reset loses it.
	sessions.end_all(user, reason=event)
	audit.record(event, actor=user, subject=user)
	return user


def recovery_complete(request: ApiRequest):
	_complete_password_token("password_reset", request, "recovery.completed")
	return {"status": "password_changed"}


def activation_check(request: ApiRequest):
	limit("token-ip", net.client_ip(), 60, 600)
	doc = _token_user("account_activation", request.body["token"])
	info = frappe.db.get_value("User", doc.user, ["email", "full_name"], as_dict=True)
	return {"valid": True, "email": info.email, "full_name": info.full_name, "expires_at": doc.expires_at}


def activation_complete(request: ApiRequest):
	user = _complete_password_token("account_activation", request, "account.activation_completed")
	account = accounts.get_account(user)
	frappe.db.set_value("Cloudy Account", account.name, "email_verified", 1)
	return {"status": "account_activated"}


# --- open registration -----------------------------------------------------------------------------


def _require_open_registration() -> None:
	if get_settings().registration_policy != "open":
		raise ApiError(403, "registration_closed", "Registration is not open on this server")


def register(request: ApiRequest):
	_require_open_registration()
	limit("register-ip", net.client_ip(), 10, 3600)
	email = accounts.normalise_email(request.body["email"])
	full_name = request.body["full_name"].strip()
	if not full_name:
		raise ApiError(
			400,
			"validation_error",
			"Invalid request",
			errors=[{"field": "full_name", "message": "is required"}],
		)
	if silently_limited("register-address", email, 3, 3600):
		return ApiResponse({"status": "verification_sent"}, 202)
	if accounts.user_exists(email):
		# The address owner learns about the attempt; the requester learns nothing.
		mail.send(email, "account_exists", link=mail.link("/recover"))
		audit.record("registration.requested", subject=email, account_exists=True)
	else:
		ttl = timedelta(hours=int(get_settings().verification_ttl_hours))
		raw = tokens.issue("email_verification", ttl, email=email, payload={"full_name": full_name})
		mail.send(
			email,
			"email_verification",
			link=mail.link("/verify-email", raw),
			expires=f"in {int(ttl.total_seconds() // 3600)} hours",
		)
		audit.record("registration.requested", subject=email, account_exists=False)
	return ApiResponse({"status": "verification_sent"}, 202)


def register_check(request: ApiRequest):
	_require_open_registration()
	limit("token-ip", net.client_ip(), 60, 600)
	doc = tokens.lookup("email_verification", request.body["token"])
	return {"valid": True, "email": doc.email, "full_name": tokens.payload(doc).get("full_name")}


def register_complete(request: ApiRequest):
	_require_open_registration()
	limit("token-ip", net.client_ip(), 60, 600)
	# The password is chosen only after the address is verified, so nobody can pre-register an
	# address they do not control and wait for its owner to confirm it.
	doc = tokens.lookup("email_verification", request.body["token"], lock=True)
	full_name = tokens.payload(doc).get("full_name") or doc.email
	passwords.check(request.body["password"], (doc.email, full_name))
	settings = get_settings()
	account = accounts.provision(
		doc.email,
		full_name,
		password=request.body["password"],
		apps={"lens": bool(settings.default_lens_access), "drive": bool(settings.default_drive_access)},
		admin=False,
		created_via="registration",
		email_verified=True,
	)
	tokens.mark_used(doc)
	audit.record("registration.completed", actor=account.user, subject=doc.email)
	return ApiResponse({"status": "account_created", "account_id": account.name}, 201)


# --- invitations (invitee side) --------------------------------------------------------------------


def invitation_check(request: ApiRequest):
	limit("token-ip", net.client_ip(), 60, 600)
	if get_settings().registration_policy == "admin":
		raise ApiError(403, "registration_closed", "Invitations are disabled on this server")
	doc = invitations.find_pending(request.body["token"])
	return {
		"valid": True,
		"email": doc.email,
		"server_name": get_settings().server_name,
		"expires_at": doc.expires_at,
		"apps": invitations.granted(doc),
	}


def invitation_accept(request: ApiRequest):
	limit("token-ip", net.client_ip(), 60, 600)
	full_name = request.body["full_name"].strip()
	if not full_name:
		raise ApiError(
			400,
			"validation_error",
			"Invalid request",
			errors=[{"field": "full_name", "message": "is required"}],
		)
	account = invitations.accept(request.body["token"], full_name, request.body["password"])
	return ApiResponse({"status": "account_created", "account_id": account.name}, 201)


TOKEN_BODY = obj({"token": TOKEN_FIELD}, ("token",))
TOKEN_PASSWORD_BODY = obj({"token": TOKEN_FIELD, "password": PASSWORD_FIELD}, ("token", "password"))
LINK_ERRORS = ("link_invalid", "rate_limited", "validation_error")

ROUTES = (
	Route("GET", "session", current, access="guest", summary="Current session and account"),
	Route(
		"POST",
		"auth/login",
		login,
		access="guest",
		summary="Sign in with e-mail address and password",
		body=obj(
			{"email": string(1, 140), "password": PASSWORD_FIELD, "device": DEVICE_FIELD},
			("email", "password"),
		),
		errors=(
			"invalid_credentials",
			"too_many_attempts",
			"rate_limited",
			"two_factor_setup_required",
			"validation_error",
		),
	),
	Route(
		"POST",
		"auth/login/two-factor",
		login_two_factor,
		access="guest",
		summary="Complete sign-in with a one-time code",
		body=obj({"challenge": TOKEN_FIELD, "code": string(6, 6, pattern=r"\d{6}")}, ("challenge", "code")),
		errors=(
			"challenge_expired",
			"invalid_code",
			"invalid_credentials",
			"too_many_attempts",
			"rate_limited",
		),
	),
	Route("POST", "auth/logout", logout, summary="Sign out of this device", status=204),
	Route(
		"POST",
		"auth/recovery",
		recovery_request,
		access="guest",
		summary="Request a password reset link (same answer for every address)",
		body=obj({"email": EMAIL_FIELD}, ("email",)),
		status=202,
		errors=("rate_limited", "validation_error"),
	),
	Route(
		"POST",
		"auth/recovery/check",
		recovery_check,
		access="guest",
		summary="Check a password reset link",
		body=TOKEN_BODY,
		errors=LINK_ERRORS,
	),
	Route(
		"POST",
		"auth/recovery/complete",
		recovery_complete,
		access="guest",
		summary="Set a new password with a reset link; signs out every device",
		body=TOKEN_PASSWORD_BODY,
		errors=(*LINK_ERRORS, "weak_password"),
	),
	Route(
		"POST",
		"auth/activation/check",
		activation_check,
		access="guest",
		summary="Check an account activation link",
		body=TOKEN_BODY,
		errors=LINK_ERRORS,
	),
	Route(
		"POST",
		"auth/activation/complete",
		activation_complete,
		access="guest",
		summary="Choose the password of an administrator-created account",
		body=TOKEN_PASSWORD_BODY,
		errors=(*LINK_ERRORS, "weak_password"),
	),
	Route(
		"POST",
		"auth/register",
		register,
		access="guest",
		summary="Start open registration (sends a verification link)",
		body=obj({"email": EMAIL_FIELD, "full_name": NAME_FIELD}, ("email", "full_name")),
		status=202,
		errors=("registration_closed", "rate_limited", "validation_error"),
	),
	Route(
		"POST",
		"auth/register/check",
		register_check,
		access="guest",
		summary="Check an e-mail verification link",
		body=TOKEN_BODY,
		errors=("registration_closed", *LINK_ERRORS),
	),
	Route(
		"POST",
		"auth/register/complete",
		register_complete,
		access="guest",
		summary="Verify the e-mail address, choose a password and create the account",
		body=TOKEN_PASSWORD_BODY,
		status=201,
		errors=("registration_closed", "account_exists", "weak_password", *LINK_ERRORS),
	),
	Route(
		"POST",
		"auth/invitations/check",
		invitation_check,
		access="guest",
		summary="Check an invitation link",
		body=TOKEN_BODY,
		errors=("registration_closed", *LINK_ERRORS),
	),
	Route(
		"POST",
		"auth/invitations/accept",
		invitation_accept,
		access="guest",
		summary="Accept an invitation and create the account",
		body=obj(
			{"token": TOKEN_FIELD, "full_name": NAME_FIELD, "password": PASSWORD_FIELD},
			("token", "full_name", "password"),
		),
		status=201,
		errors=("registration_closed", "account_exists", "weak_password", *LINK_ERRORS),
	),
)
