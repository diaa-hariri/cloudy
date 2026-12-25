"""Platform administration: accounts, invitations, settings and the audit trail.

Every route here requires the "Cloudy Admin" (or "System Manager") role. Frappe's built-in users and
System Managers are visible but cannot be modified through this API, and an administrator cannot
deactivate or demote themselves.
"""

from __future__ import annotations

import json
from datetime import timedelta

import frappe

from cloudy_core import audit, mail
from cloudy_core import settings as platform_settings
from cloudy_core.api.router import ApiError, ApiRequest, ApiResponse, Route
from cloudy_core.api.schema import BOOLEAN, EMAIL_FIELD, NAME_FIELD, PASSWORD_FIELD, obj, string
from cloudy_core.identity import accounts, invitations, sessions, tokens, twofactor
from cloudy_core.settings import get_settings
from cloudy_core.timeutil import to_iso, to_system

# Access to every app an account can be given (D-189); ids of apps not installed are ignored.
USER_APPS_FIELD = obj({a: BOOLEAN for a in ("lens", "drive", "basket", "agenda", "tempo", "flow")})
# Server defaults for new accounts: Lens and Drive only (the other apps are always granted explicitly).
APPS_FIELD = obj({"lens": BOOLEAN, "drive": BOOLEAN})
PAGE_QUERY = {
	"limit": {"type": "integer", "minimum": 1, "maximum": 200},
	"offset": {"type": "integer", "minimum": 0, "maximum": 100_000},
}


def _default_apps(requested: dict | None) -> dict[str, bool]:
	s = get_settings()
	apps = {"lens": bool(s.default_lens_access), "drive": bool(s.default_drive_access)}
	apps.update({k: bool(v) for k, v in (requested or {}).items()})
	return apps


# --- accounts --------------------------------------------------------------------------------------


def list_users(request: ApiRequest):
	q = request.query
	conditions = ["hr.role in %(roles)s"]
	values: dict = {"roles": (accounts.ROLE_USER, accounts.ROLE_ADMIN)}
	if q.get("q"):
		conditions.append("(u.name like %(q)s or u.full_name like %(q)s)")
		values["q"] = "%" + q["q"].replace("%", r"\%").replace("_", r"\_") + "%"
	if "enabled" in q:
		conditions.append("u.enabled = %(enabled)s")
		values["enabled"] = int(q["enabled"])
	values["limit"], values["offset"] = q.get("limit", 50), q.get("offset", 0)
	names = frappe.db.sql(
		f"""select distinct u.name from `tabUser` u join `tabHas Role` hr on hr.parent = u.name
		and hr.parenttype = 'User' where {" and ".join(conditions)}
		order by u.creation desc limit %(limit)s offset %(offset)s""",
		values,
		pluck=True,
	)
	return {"users": [accounts.summary(name) for name in names]}


def create_user(request: ApiRequest):
	body = request.body
	email = accounts.normalise_email(body["email"])
	full_name = body["full_name"].strip()
	if not full_name:
		raise ApiError(
			400,
			"validation_error",
			"Invalid request",
			errors=[{"field": "full_name", "message": "is required"}],
		)
	account = accounts.provision(
		email,
		full_name,
		password=None,
		apps=_default_apps(body.get("apps")),
		admin=bool(body.get("admin")),
		created_via="admin",
		email_verified=False,
	)
	link, delivered = _activation_link(account.user)
	return ApiResponse(
		{"user": accounts.summary(account.user), "activation_url": link, "delivered": delivered}, 201
	)


def _activation_link(user: str) -> tuple[str, bool]:
	ttl = timedelta(hours=int(get_settings().invitation_ttl_hours))
	raw = tokens.issue("account_activation", ttl, user=user)
	link = mail.link("/activate", raw)
	delivered = mail.send(
		user, "account_activation", link=link, expires=f"in {int(ttl.total_seconds() // 3600)} hours"
	)
	audit.record("account.activation_link_issued", subject=user, delivered=delivered)
	return link, delivered


def get_user(request: ApiRequest):
	return accounts.summary(accounts.user_of_account(request.params["account_id"]))


def _modifiable(request: ApiRequest) -> str:
	user = accounts.user_of_account(request.params["account_id"])
	if accounts.is_protected(user):
		raise ApiError(403, "protected_account", "This account cannot be changed here")
	return user


def update_user(request: ApiRequest):
	user = _modifiable(request)
	body = request.body
	if user == request.user and (body.get("enabled") is False or body.get("admin") is False):
		raise ApiError(409, "self_lockout", "You cannot deactivate or demote your own account")
	if "full_name" in body:
		name = body["full_name"].strip()
		if not name:
			raise ApiError(
				400,
				"validation_error",
				"Invalid request",
				errors=[{"field": "full_name", "message": "is required"}],
			)
		doc = frappe.get_doc("User", user)
		doc.first_name, doc.middle_name, doc.last_name = name[:140], None, None
		doc.save(ignore_permissions=True)
	if "apps" in body or "admin" in body:
		accounts.set_access(user, apps=body.get("apps"), admin=body.get("admin"))
	if "enabled" in body:
		accounts.set_enabled(user, bool(body["enabled"]))
	if "quota_bytes" in body:
		account = accounts.get_account(user)
		if int(account.quota_bytes or 0) != body["quota_bytes"]:
			# A lower quota never deletes data: further uploads are refused until usage is below it.
			account.db_set("quota_bytes", body["quota_bytes"])
			audit.record("account.quota_changed", subject=user, quota_bytes=body["quota_bytes"])
	return accounts.summary(user)


def revoke_user_sessions(request: ApiRequest):
	user = _modifiable(request)
	sessions.end_all(user, reason="revoked_by_admin")
	return {"status": "sessions_revoked"}


def reset_user_two_factor(request: ApiRequest):
	from cloudy_core.identity import admin_policy

	admin_policy.reset_account_two_factor(_modifiable(request), via="admin")
	return ApiResponse(None, 204)


def reissue_activation(request: ApiRequest):
	user = _modifiable(request)
	if not frappe.db.get_value("User", user, "enabled"):
		raise ApiError(409, "account_disabled", "Activate the account first")
	link, delivered = _activation_link(user)
	return {"activation_url": link, "delivered": delivered}


# --- invitations -----------------------------------------------------------------------------------


def list_invitations(request: ApiRequest):
	status = request.query.get("status")
	filters = {}
	if status in ("pending", "accepted", "revoked"):
		filters["status"] = status
	elif status == "expired":
		filters = [
			["status", "=", "pending"],
			["expires_at", "is", "set"],
			["expires_at", "<=", frappe.utils.now_datetime()],
		]
	names = frappe.get_all(
		"Cloudy Invitation",
		filters=filters,
		pluck="name",
		order_by="creation desc",
		limit=request.query.get("limit", 50),
		start=request.query.get("offset", 0),
	)
	return {"invitations": [invitations.view(frappe.get_doc("Cloudy Invitation", n)) for n in names]}


def create_invitation(request: ApiRequest):
	if get_settings().registration_policy == "admin":
		raise ApiError(
			409, "invitations_disabled", "The registration policy allows administrator-created accounts only"
		)
	email = accounts.normalise_email(request.body["email"])
	doc, raw, delivered = invitations.create(
		email, _default_apps(request.body.get("apps")), bool(request.body.get("admin")), request.user
	)
	return ApiResponse(
		{
			"invitation": invitations.view(doc),
			"accept_url": mail.link("/invite", raw),
			"delivered": delivered,
		},
		201,
	)


def revoke_invitation(request: ApiRequest):
	invitations.revoke(invitations.get(request.params["invitation_id"]), request.user)
	return ApiResponse(None, 204)


# --- settings and audit ----------------------------------------------------------------------------


def get_platform_settings(request: ApiRequest):
	return platform_settings.admin_view()


def update_platform_settings(request: ApiRequest):
	platform_settings.update(request.body)
	return platform_settings.admin_view()


def set_admin_two_factor(request: ApiRequest):
	"""The administrators' 2FA policy, apart from the other settings: it needs the password (a fresh
	reauthentication in this very request) and, from an administrator who uses 2FA, the authenticator code.
	Turning it on is refused to an administrator who has not enrolled, who would lose administration at once."""
	from cloudy_core.api.account import _confirm_password
	from cloudy_core.api.auth import limit
	from cloudy_core.identity import admin_policy

	wanted = request.body["required"]
	user = request.user
	try:
		_confirm_password(user, request.body["password"])
	except ApiError as e:
		if e.code == "wrong_password":
			admin_policy.refuse("wrong_password", "settings", wanted)
		raise
	if twofactor.is_enabled(user):
		limit("two-factor-confirm", user, 10, 600)
		if not twofactor.verify(user, request.body.get("code") or ""):
			admin_policy.refuse("invalid_code", "settings", wanted)
			raise ApiError(403, "invalid_code", "Incorrect verification code")
	elif wanted:
		admin_policy.refuse("actor_without_two_factor", "settings", wanted)
		raise ApiError(
			409,
			"two_factor_not_enabled",
			"Turn on two-factor authentication for your own account before requiring it for administrators",
		)
	admin_policy.set_required(wanted, via="settings")
	return platform_settings.admin_view()


def list_audit_events(request: ApiRequest):
	q = request.query
	filters: dict = {}
	for key in ("event", "actor", "subject", "outcome"):
		if q.get(key):
			filters[key] = q[key]
	if q.get("before"):
		try:
			filters["creation"] = ["<", to_system(q["before"])]
		except Exception:
			raise ApiError(
				400,
				"validation_error",
				"Invalid request",
				errors=[{"field": "before", "message": "must be a timestamp"}],
			) from None
	rows = frappe.get_all(
		"Cloudy Audit Event",
		filters=filters,
		fields=[
			"name",
			"creation",
			"event",
			"outcome",
			"actor",
			"subject",
			"ip",
			"user_agent",
			"request_id",
			"details",
		],
		order_by="creation desc",
		limit=q.get("limit", 50),
	)
	events = [
		{
			"id": r.name,
			"at": r.creation,
			"event": r.event,
			"outcome": r.outcome,
			"actor": r.actor,
			"subject": r.subject,
			"ip": r.ip,
			"user_agent": r.user_agent,
			"request_id": r.request_id,
			"details": json.loads(r.details) if r.details else {},
		}
		for r in rows
	]
	return {"events": events, "next_before": to_iso(events[-1]["at"]) if events else None}


SETTINGS_BODY = obj(
	{
		"server_name": string(1, 80),
		"registration_policy": {"type": "string", "enum": list(platform_settings.REGISTRATION_POLICIES)},
		"default_app_access": APPS_FIELD,
		"invitation_ttl_hours": {"type": "integer"},
		"verification_ttl_hours": {"type": "integer"},
		"recovery_ttl_minutes": {"type": "integer"},
		"session_idle_hours": {"type": "integer"},
		"session_max_age_days": {"type": "integer"},
		"login_max_failures": {"type": "integer"},
		"login_lockout_minutes": {"type": "integer"},
		"min_password_length": {"type": "integer"},
		"min_password_score": {"type": "integer", "minimum": 0, "maximum": 4},
		"audit_retention_days": {"type": "integer"},
		"share_links_enabled": BOOLEAN,
		"share_link_max_days": {"type": "integer", "minimum": 0, "maximum": 3650},
		"storage": obj(
			{
				"root": {"type": "string", "maxLength": 255, "nullable": True},
				"default_quota_gb": {"type": "integer", "minimum": 0},
				**{
					key: {"type": "integer", "minimum": 1}
					for key in platform_settings.STORAGE_EDITABLE
					if key != "default_quota_gb"
				},
			}
		),
	}
)
ADMIN_ERRORS = ("not_found", "protected_account", "validation_error")


def schedule_deletion(request: ApiRequest):
	from cloudy_core import account_deletion

	user = _modifiable(request)
	if user == request.user:
		raise ApiError(409, "self_lockout", "Delete your own account from your settings")
	return ApiResponse(account_deletion.schedule(user, request.user), 202)


def cancel_deletion(request: ApiRequest):
	from cloudy_core import account_deletion

	account_deletion.cancel(_modifiable(request), request.user)
	return accounts.summary(accounts.user_of_account(request.params["account_id"]))


ROUTES = (
	Route(
		"POST",
		"admin/users/{account_id}/deletion",
		schedule_deletion,
		access="admin",
		status=202,
		summary="Schedule an account's deletion (disabled now, deleted after the grace period)",
		errors=(*ADMIN_ERRORS, "self_lockout", "last_admin", "deletion_already_scheduled"),
	),
	Route(
		"DELETE",
		"admin/users/{account_id}/deletion",
		cancel_deletion,
		access="admin",
		summary="Cancel a scheduled deletion during the grace period (the account is enabled again)",
		errors=(*ADMIN_ERRORS, "deletion_not_scheduled"),
	),
	Route(
		"GET",
		"admin/users",
		list_users,
		access="admin",
		summary="List Cloudy accounts",
		query=obj({"q": string(1, 100), "enabled": BOOLEAN, **PAGE_QUERY}),
	),
	Route(
		"POST",
		"admin/users",
		create_user,
		access="admin",
		summary="Create an account; returns a single-use activation link",
		body=obj(
			{"email": EMAIL_FIELD, "full_name": NAME_FIELD, "apps": USER_APPS_FIELD, "admin": BOOLEAN},
			("email", "full_name"),
		),
		status=201,
		errors=("account_exists", "validation_error"),
	),
	Route(
		"GET",
		"admin/users/{account_id}",
		get_user,
		access="admin",
		summary="One account",
		errors=("not_found",),
	),
	Route(
		"PATCH",
		"admin/users/{account_id}",
		update_user,
		access="admin",
		summary="Activate, deactivate, rename, change app and admin access or the storage quota",
		body=obj(
			{
				"full_name": NAME_FIELD,
				"enabled": BOOLEAN,
				"apps": USER_APPS_FIELD,
				"admin": BOOLEAN,
				"quota_bytes": {"type": "integer", "minimum": 0, "maximum": 1 << 50},
			}
		),
		errors=(*ADMIN_ERRORS, "self_lockout"),
	),
	Route(
		"POST",
		"admin/users/{account_id}/sessions/revoke",
		revoke_user_sessions,
		access="admin",
		summary="Sign the account out everywhere",
		errors=ADMIN_ERRORS,
	),
	Route(
		"DELETE",
		"admin/users/{account_id}/two-factor",
		reset_user_two_factor,
		access="admin",
		summary="Remove the account's two-factor enrollment (lost authenticator)",
		status=204,
		errors=ADMIN_ERRORS,
	),
	Route(
		"POST",
		"admin/users/{account_id}/activation",
		reissue_activation,
		access="admin",
		summary="Issue a new activation (set password) link",
		errors=(*ADMIN_ERRORS, "account_disabled"),
	),
	Route(
		"GET",
		"admin/invitations",
		list_invitations,
		access="admin",
		summary="List invitations",
		query=obj(
			{
				"status": {"type": "string", "enum": ["pending", "accepted", "revoked", "expired"]},
				**PAGE_QUERY,
			}
		),
	),
	Route(
		"POST",
		"admin/invitations",
		create_invitation,
		access="admin",
		summary="Invite someone; returns the single-use acceptance link",
		body=obj({"email": EMAIL_FIELD, "apps": USER_APPS_FIELD, "admin": BOOLEAN}, ("email",)),
		status=201,
		errors=("account_exists", "invitations_disabled", "validation_error"),
	),
	Route(
		"DELETE",
		"admin/invitations/{invitation_id}",
		revoke_invitation,
		access="admin",
		summary="Revoke a pending invitation (idempotent)",
		status=204,
		errors=("not_found", "invitation_accepted"),
	),
	Route("GET", "admin/settings", get_platform_settings, access="admin", summary="Platform settings"),
	Route(
		"PATCH",
		"admin/settings",
		update_platform_settings,
		access="admin",
		summary="Change platform settings",
		body=SETTINGS_BODY,
		errors=("validation_error",),
	),
	Route(
		"PUT",
		"admin/settings/admin-two-factor",
		set_admin_two_factor,
		access="admin",
		summary="Require two-factor authentication for administrators, or not (password, and code if enrolled)",
		body=obj(
			{"required": BOOLEAN, "password": PASSWORD_FIELD, "code": string(0, 12)}, ("required", "password")
		),
		errors=("wrong_password", "invalid_code", "two_factor_not_enabled", "rate_limited"),
	),
	Route(
		"GET",
		"admin/audit-events",
		list_audit_events,
		access="admin",
		summary="Audit trail, newest first",
		query=obj(
			{
				"event": string(1, 80),
				"actor": string(1, 140),
				"subject": string(1, 140),
				"outcome": {"type": "string", "enum": ["success", "failure", "denied"]},
				"before": string(1, 40),
				"limit": {"type": "integer", "minimum": 1, "maximum": 200},
			}
		),
	),
)
