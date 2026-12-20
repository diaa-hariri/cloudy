"""Cloudy accounts on top of the native Frappe User.

Permission model (all native Frappe roles, none with Desk access):
- "Cloudy User": may sign in to Cloudy. Every provisioned account has it.
- "Cloudy Admin": platform administrator (Cloudy admin API). No Desk access.
- one role per app ("Lens User", "Drive User"), declared by the apps through the `cloudy_apps` hook.
"System Manager" (Administrator) is Frappe's own break-glass role and is never granted by Cloudy.
Activation is User.enabled. Every account has a Cloudy Account record whose session epoch, when
incremented, invalidates all of the account's sessions at their next request.
"""

from __future__ import annotations

import frappe
from frappe.utils.password import update_password

from cloudy_core import audit
from cloudy_core.api.router import ApiError
from cloudy_core.api.schema import EMAIL
from cloudy_core.apps import registry
from cloudy_core.timeutil import to_iso

ROLE_USER = "Cloudy User"
ROLE_ADMIN = "Cloudy Admin"
SYSTEM_MANAGER = "System Manager"
PROTECTED_USERS = frozenset({"Administrator", "Guest"})


def normalise_email(value) -> str:
	email = (value or "").strip().lower() if isinstance(value, str) else ""
	if not EMAIL.match(email) or len(email) > 140:
		raise ApiError(
			400,
			"validation_error",
			"Invalid request",
			errors=[{"field": "email", "message": "must be a valid email"}],
		)
	return email


def user_exists(email: str) -> bool:
	return bool(frappe.db.exists("User", email) or frappe.db.exists("User", {"email": email}))


def can_sign_in(user: str) -> bool:
	if user in PROTECTED_USERS and user != "Administrator":
		return False
	roles = set(frappe.get_roles(user))
	return bool(roles & {ROLE_USER, ROLE_ADMIN, SYSTEM_MANAGER})


def is_protected(user: str) -> bool:
	"""Accounts the Cloudy admin API must not modify: Frappe's built-in and System Manager users."""
	return user in PROTECTED_USERS or SYSTEM_MANAGER in frappe.get_roles(user)


def get_account(user: str, create: bool = True):
	name = frappe.db.get_value("Cloudy Account", {"user": user})
	if name:
		return frappe.get_doc("Cloudy Account", name)
	if not create:
		return None
	doc = frappe.get_doc(
		{"doctype": "Cloudy Account", "user": user, "created_via": "system", "session_epoch": 1}
	)
	doc.insert(ignore_permissions=True)
	return doc


def user_of_account(account_id: str) -> str:
	from cloudy_core.api.schema import UUID

	if not isinstance(account_id, str) or not UUID.match(account_id):
		raise ApiError(404, "not_found", "Not found")
	user = frappe.db.get_value("Cloudy Account", account_id, "user")
	if not user:
		raise ApiError(404, "not_found", "Not found")
	return user


def app_roles() -> dict[str, str]:
	return {app["id"]: app["role"] for app in registry()}


def provision(
	email: str,
	full_name: str,
	*,
	password: str | None,
	apps: dict[str, bool],
	admin: bool,
	created_via: str,
	email_verified: bool,
):
	"""Create the User, its roles and its Cloudy Account in the current transaction."""
	if user_exists(email):
		raise ApiError(409, "account_exists", "An account with this e-mail address already exists")
	roles = [ROLE_USER]
	roles += [role for app_id, role in app_roles().items() if apps.get(app_id)]
	if admin:
		roles.append(ROLE_ADMIN)
	user = frappe.get_doc(
		{
			"doctype": "User",
			"email": email,
			"first_name": full_name.strip()[:140],
			"enabled": 1,
			"user_type": "Website User",
			"send_welcome_email": 0,
			"roles": [{"role": role} for role in roles],
		}
	)
	user.flags.no_welcome_mail = True
	user.insert(ignore_permissions=True)
	if password:
		update_password(user.name, password)
	account = frappe.get_doc(
		{
			"doctype": "Cloudy Account",
			"user": user.name,
			"created_via": created_via,
			"email_verified": int(email_verified),
			"session_epoch": 1,
		}
	)
	account.insert(ignore_permissions=True)
	if frappe.db.exists("Cloudy Blob", {"user": user.name}):
		# Files stored for this address survived an earlier account (they await GC or re-use):
		# the new account's usage starts from them, as deduplication will reference them again.
		from cloudy_core.storage import engine

		engine._recount_usage(user.name, reason="account_created")
	audit.record(
		"account.created",
		subject=user.name,
		via=created_via,
		apps=sorted(a for a, on in apps.items() if on),
		admin=admin,
	)
	return account


def access(user: str, effective: bool = True) -> dict:
	"""`apps`: what the person can use (the app is on and they hold its role, D-189); with effective=False,
	the roles they hold whatever the apps' state (administration of accounts). `app_states` tells clients
	which apps are off, so they show the "turned off" screen rather than "no access"."""
	from cloudy_core.apps import states

	roles = set(frappe.get_roles(user))
	on = states()
	return {
		"apps": {
			app_id: role in roles and (on.get(app_id, False) or not effective)
			for app_id, role in app_roles().items()
		},
		"app_states": on,
		"admin": bool(roles & {ROLE_ADMIN, SYSTEM_MANAGER}),
	}


def set_access(user: str, *, apps: dict[str, bool] | None = None, admin: bool | None = None) -> dict:
	"""Grant or remove app and admin roles. Returns the changes that were made."""
	wanted: dict[str, bool] = {}
	for app_id, role in app_roles().items():
		if apps and app_id in apps:
			wanted[role] = bool(apps[app_id])
	if admin is not None:
		wanted[ROLE_ADMIN] = bool(admin)
	current = set(frappe.get_roles(user))
	add = [role for role, on in wanted.items() if on and role not in current]
	remove = [role for role, on in wanted.items() if not on and role in current]
	if add or remove:
		# The caller was authorised by the API (admin route); User.add_roles would demand Desk rights.
		doc = frappe.get_doc("User", user)
		doc.set("roles", [row for row in doc.roles if row.role not in remove])
		for role in add:
			doc.append("roles", {"role": role})
		doc.save(ignore_permissions=True)
		frappe.clear_cache(user=user)
		audit.record("account.access_changed", subject=user, granted=add, removed=remove)
	return {"granted": add, "removed": remove}


def set_enabled(user: str, enabled: bool) -> bool:
	"""Activate or deactivate an account. Deactivation ends every session immediately."""
	from cloudy_core.identity import sessions

	current = bool(frappe.db.get_value("User", user, "enabled"))
	if current == enabled:
		return False
	doc = frappe.get_doc("User", user)
	doc.enabled = int(enabled)
	doc.save(ignore_permissions=True)
	if not enabled:
		sessions.end_all(user, reason="account_deactivated")
	audit.record("account.activated" if enabled else "account.deactivated", subject=user)
	return True


def bump_epoch(user: str) -> int:
	account = get_account(user)
	frappe.db.sql(
		"update `tabCloudy Account` set session_epoch = session_epoch + 1 where name = %s", account.name
	)
	return int(frappe.db.get_value("Cloudy Account", account.name, "session_epoch"))


def set_password(user: str, password: str) -> None:
	update_password(user, password)
	frappe.db.set_value("User", user, "last_password_reset_date", frappe.utils.today(), update_modified=False)


def summary(user: str) -> dict:
	"""Account as shown to administrators."""
	account = get_account(user)
	info = frappe.db.get_value(
		"User", user, ["full_name", "email", "enabled", "creation", "last_active"], as_dict=True
	)
	return {
		"id": account.name,
		"email": info.email,
		"full_name": info.full_name,
		"enabled": bool(info.enabled),
		"protected": is_protected(user),
		**access(user, effective=False),
		"two_factor": bool(account.two_factor_enabled),
		"email_verified": bool(account.email_verified),
		"created_via": account.created_via,
		"created_at": info.creation,
		"last_active_at": info.last_active,
		# 0 = the platform default quota (settings.storage.default_quota_gb).
		"quota_bytes": int(account.quota_bytes or 0),
		"used_bytes": int(account.used_bytes or 0),
		# Scheduled deletion (account_deletion): when, or None.
		"deletion_due_at": to_iso(frappe.utils.get_datetime(account.deletion_due_at))
		if account.get("deletion_due_at")
		else None,
	}
