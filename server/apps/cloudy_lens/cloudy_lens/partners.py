"""Partner sharing (design 36; Immich's "partner sharing"): an account shares its whole Lens library with
another account, which can then browse it read-only (its timeline: not the archive, the trash or the
locked folder). Either side can end it. Sharing is one-way; two people who want to see each other's
photos each add the other.
"""

from __future__ import annotations

import frappe
from cloudy_core.api.router import ApiError


def display_name(user: str) -> str:
	return frappe.db.get_value("User", user, "full_name") or user


def _view(row, other: str) -> dict:
	return {"id": row.name, "email": other, "name": display_name(other), "since": row.creation}


def listing(user: str) -> dict:
	"""Who sees my library, and whose libraries I see."""
	mine = frappe.get_all(
		"Lens Partner",
		filters={"owner_user": user},
		fields=["name", "partner", "creation"],
		order_by="creation",
	)
	theirs = frappe.get_all(
		"Lens Partner",
		filters={"partner": user},
		fields=["name", "owner_user", "creation"],
		order_by="creation",
	)
	return {
		"shared_by_me": [_view(r, r.partner) for r in mine],
		"shared_with_me": [_view(r, r.owner_user) for r in theirs],
	}


def add(user: str, email: str) -> dict:
	"""Share my library with another Cloudy account that has Lens."""
	from cloudy_core import audit
	from cloudy_core.identity import accounts
	from cloudy_core.notifications import notify

	email = accounts.normalise_email(email)
	if email == user:
		raise ApiError(409, "share_self", "This is your own library")
	if (
		not accounts.user_exists(email)
		or not accounts.can_sign_in(email)
		or not accounts.access(email)["apps"].get("lens")
	):
		raise ApiError(404, "recipient_not_found", "No Cloudy account with Lens uses this address")
	existing = frappe.db.get_value("Lens Partner", {"owner_user": user, "partner": email}, "name")
	if not existing:
		doc = frappe.get_doc({"doctype": "Lens Partner", "owner_user": user, "partner": email}).insert(
			ignore_permissions=True
		)
		audit.record("lens.partner_added", subject=email)
		notify(email, "lens.partner.shared", {"owner": display_name(user)}, f"/lens/partners/{doc.name}")
	return listing(user)


def remove(user: str, partner_id: str) -> dict:
	"""The owner stops sharing, or the partner stops seeing it."""
	from cloudy_core import audit

	row = frappe.db.get_value(
		"Lens Partner", partner_id or "", ["name", "owner_user", "partner"], as_dict=True
	)
	if not row or user not in (row.owner_user, row.partner):
		raise ApiError(404, "not_found", "Not found")
	frappe.db.delete("Lens Partner", {"name": row.name})
	audit.record("lens.partner_removed", subject=row.partner if user == row.owner_user else row.owner_user)
	return listing(user)


def resolve(user: str, partner_id: str) -> str:
	"""The library owner of a partnership whose partner is `user` (partner pages: /lens/partners/<id>);
	otherwise 404."""
	owner = frappe.db.get_value("Lens Partner", {"name": partner_id or "", "partner": user}, "owner_user")
	if not owner:
		raise ApiError(404, "not_found", "Not found")
	return owner


def shares_with(owner: str, user: str) -> bool:
	return bool(frappe.db.exists("Lens Partner", {"owner_user": owner, "partner": user}))


def forget_user(user: str) -> None:
	frappe.db.delete("Lens Partner", {"owner_user": user})
	frappe.db.delete("Lens Partner", {"partner": user})
