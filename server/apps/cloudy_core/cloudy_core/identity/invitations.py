"""Invitations: single-use, expiring, revocable links that create an account when accepted."""

from __future__ import annotations

import json
from datetime import timedelta

import frappe
from frappe.utils import now_datetime

from cloudy_core import audit, mail
from cloudy_core.api.router import ApiError
from cloudy_core.api.schema import UUID
from cloudy_core.identity import accounts, tokens
from cloudy_core.settings import get_settings


def status_of(doc) -> str:
	if doc.status == "pending" and doc.expires_at <= now_datetime():
		return "expired"
	return doc.status


# Lens and Drive keep their own columns (read by earlier releases too); every other app is in `grant_apps` (D-190).
CORE_GRANTS = {"lens": "grant_lens", "drive": "grant_drive"}


def granted(doc) -> dict[str, bool]:
	"""The access an invitation gives, for every installed app; apps it does not name are not granted."""
	try:
		others = set(json.loads(doc.get("grant_apps") or "[]"))
	except ValueError:
		others = set()
	return {
		app_id: bool(doc.get(CORE_GRANTS[app_id])) if app_id in CORE_GRANTS else app_id in others
		for app_id in accounts.app_roles()
	}


def view(doc) -> dict:
	return {
		"id": doc.name,
		"email": doc.email,
		"status": status_of(doc),
		"apps": granted(doc),
		"admin": bool(doc.grant_admin),
		"invited_by": doc.invited_by,
		"created_at": doc.creation,
		"expires_at": doc.expires_at,
		"accepted_at": doc.accepted_at,
		"revoked_at": doc.revoked_at,
	}


def create(email: str, apps: dict[str, bool], admin: bool, invited_by: str) -> tuple:
	"""Create an invitation (replacing a pending one for the same address); returns (doc, raw token, delivered)."""
	if accounts.user_exists(email):
		raise ApiError(409, "account_exists", "An account with this e-mail address already exists")
	for name in frappe.get_all(
		"Cloudy Invitation", filters={"email": email, "status": "pending"}, pluck="name"
	):
		revoke(frappe.get_doc("Cloudy Invitation", name), invited_by, reason="replaced")
	settings = get_settings()
	raw = tokens.new_token()
	doc = frappe.get_doc(
		{
			"doctype": "Cloudy Invitation",
			"email": email,
			"status": "pending",
			"token_hash": tokens.hash_token(raw),
			"expires_at": now_datetime() + timedelta(hours=int(settings.invitation_ttl_hours)),
			"grant_lens": int(bool(apps.get("lens"))),
			"grant_drive": int(bool(apps.get("drive"))),
			"grant_apps": json.dumps(
				sorted(a for a in accounts.app_roles() if a not in CORE_GRANTS and apps.get(a))
			),
			"grant_admin": int(bool(admin)),
			"invited_by": invited_by,
		}
	).insert(ignore_permissions=True)
	delivered = mail.send(
		email,
		"invitation",
		inviter=frappe.utils.get_fullname(invited_by),
		link=mail.link("/invite", raw),
		expires=str(doc.expires_at)[:16],
	)
	audit.record(
		"invitation.created",
		actor=invited_by,
		subject=email,
		invitation=doc.name,
		admin=bool(admin),
		delivered=delivered,
	)
	return doc, raw, delivered


def get(invitation_id: str):
	if not isinstance(invitation_id, str) or not UUID.match(invitation_id):
		raise ApiError(404, "not_found", "Not found")
	if not frappe.db.exists("Cloudy Invitation", invitation_id):
		raise ApiError(404, "not_found", "Not found")
	return frappe.get_doc("Cloudy Invitation", invitation_id)


def revoke(doc, by: str, reason: str = "revoked") -> bool:
	if doc.status == "revoked":
		return False
	if doc.status == "accepted":
		raise ApiError(409, "invitation_accepted", "The invitation was already accepted")
	doc.db_set({"status": "revoked", "revoked_by": by, "revoked_at": now_datetime()}, update_modified=False)
	audit.record("invitation.revoked", actor=by, subject=doc.email, invitation=doc.name, reason=reason)
	return True


def find_pending(raw, *, lock: bool = False):
	"""The pending, unexpired invitation for a raw token, or the uniform 410."""
	if not tokens.well_formed(raw):
		raise tokens.invalid_link()
	# State is judged from this (locking) read, never from an earlier snapshot.
	lock_clause = " for update" if lock else ""
	rows = frappe.db.sql(
		"select name, status, expires_at from `tabCloudy Invitation` where token_hash = %s" + lock_clause,
		tokens.hash_token(raw),
		as_dict=True,
	)
	if not rows or rows[0].status != "pending" or rows[0].expires_at <= now_datetime():
		raise tokens.invalid_link()
	return frappe.get_doc("Cloudy Invitation", rows[0].name)


def accept(raw: str, full_name: str, password: str):
	from cloudy_core.identity import passwords

	if get_settings().registration_policy == "admin":
		raise ApiError(403, "registration_closed", "Invitations are disabled on this server")
	# The row lock serialises concurrent acceptances of one link: only the first one succeeds.
	doc = find_pending(raw, lock=True)
	passwords.check(password, (doc.email, full_name))
	account = accounts.provision(
		doc.email,
		full_name,
		password=password,
		apps=granted(doc),
		admin=bool(doc.grant_admin),
		created_via="invitation",
		email_verified=True,
	)
	doc.db_set(
		{"status": "accepted", "accepted_by": account.user, "accepted_at": now_datetime()},
		update_modified=False,
	)
	audit.record("invitation.accepted", actor=account.user, subject=doc.email, invitation=doc.name)
	return account
