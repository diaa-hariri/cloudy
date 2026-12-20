"""Server policy: must administrators use two-factor authentication? (`admin_two_factor_required`, on by default.)

The server owner chooses it at setup (`prod_provision.py owner … optional`), later in Administration > Settings >
Security (PUT admin/settings/admin-two-factor: password, plus the authenticator code when the administrator
uses 2FA), or from the server's shell for recovery (`bench … cloudy-admin-two-factor`). It is enforced in one
place, `router.admin_needs_two_factor`, used by the admin API routes and by the guard for Desk and Frappe's API.
Two-factor authentication itself stays available, and unchanged, for every account whatever the policy.
Every change is audited (`security.admin_two_factor_policy`, with its source); refused attempts too.
"""

from __future__ import annotations

import frappe

EVENT = "security.admin_two_factor_policy"


def required() -> bool:
	from cloudy_core.settings import get_settings

	return bool(get_settings().admin_two_factor_required)


def set_required(value: bool, via: str, actor: str | None = None) -> bool:
	"""Store the policy; returns whether it changed. `via` says where: settings, setup or operator."""
	from cloudy_core import audit

	before = required()
	if before == bool(value):
		return False
	doc = frappe.get_doc("Cloudy Settings")
	doc.admin_two_factor_required = int(bool(value))
	doc.save(ignore_permissions=True)
	audit.record(EVENT, actor=actor, required=bool(value), previous=before, via=via)
	return True


def refuse(reason: str, via: str, wanted: bool, actor: str | None = None) -> None:
	from cloudy_core import audit

	audit.record(EVENT, "denied", actor=actor, required=bool(wanted), via=via, reason=reason)


def reset_account_two_factor(user: str, via: str, actor: str | None = None) -> bool:
	"""Recovery for an account whose authenticator is lost (an administrator's page, or the server's shell when
	no other administrator can): TOTP removed, every session ended. The account enrols again at its next
	sign-in when the policy requires it. Returns whether 2FA was on."""
	from cloudy_core import audit
	from cloudy_core.identity import sessions, twofactor

	if not twofactor.is_enabled(user):
		return False
	twofactor.disable(user)
	sessions.end_all(user, reason=f"two_factor_reset_by_{via}")
	audit.record(
		"two_factor.reset_by_admin" if via == "admin" else f"two_factor.reset_by_{via}",
		actor=actor,
		subject=user,
	)
	return True
