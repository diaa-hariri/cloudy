"""Password verification with uniform timing for unknown accounts."""

from __future__ import annotations

import frappe
from frappe.utils.password import passlibctx

_dummy_hash: str | None = None


def _dummy() -> str:
	global _dummy_hash
	if _dummy_hash is None:
		_dummy_hash = passlibctx.hash(frappe.generate_hash(length=32))
	return _dummy_hash


def resolve_user(identifier: str) -> str | None:
	"""Map a sign-in identifier (e-mail address, or "Administrator") to a user name."""
	value = (identifier or "").strip().lower()
	if not value:
		return None
	if value == "administrator":
		return "Administrator"
	return frappe.db.get_value("User", {"email": value, "name": ["not in", ["Administrator", "Guest"]]})


def verify(identifier: str, password: str) -> str | None:
	"""The user name if the password matches, else None. Always performs one hash verification."""
	user = resolve_user(identifier)
	stored = None
	if user:
		rows = frappe.db.sql(
			"select password from `__Auth` where doctype = 'User' and name = %s and fieldname = 'password'"
			" and encrypted = 0",
			user,
		)
		stored = rows[0][0] if rows else None
	try:
		ok = passlibctx.verify(password, stored or _dummy())
	except ValueError, TypeError:
		ok = False
	return user if (ok and stored) else None


def verify_user(user: str, password: str) -> bool:
	"""Re-authentication of a signed-in user (password confirmation)."""
	rows = frappe.db.sql(
		"select password from `__Auth` where doctype = 'User' and name = %s and fieldname = 'password'"
		" and encrypted = 0",
		user,
	)
	stored = rows[0][0] if rows else None
	try:
		return bool(passlibctx.verify(password, stored or _dummy())) and bool(stored)
	except ValueError, TypeError:
		return False
