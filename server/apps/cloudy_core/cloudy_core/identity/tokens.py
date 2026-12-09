"""Secret tokens and single-use links.

Raw tokens are 32 random bytes (URL-safe base64, 43 characters). Only their SHA-256 hash is stored,
so a database dump does not yield usable links. Lookups happen by hash with a row lock, so two
concurrent uses of one link cannot both succeed.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import re
import secrets
from datetime import timedelta

import frappe
from frappe.utils import now_datetime

from cloudy_core.api.router import ApiError

TOKEN = re.compile(r"^[A-Za-z0-9_-]{43}$")
PURPOSES = ("password_reset", "account_activation", "email_verification")


def new_token() -> str:
	return secrets.token_urlsafe(32)


def hash_token(raw: str) -> str:
	return hashlib.sha256(raw.encode()).hexdigest()


def well_formed(raw) -> bool:
	return isinstance(raw, str) and bool(TOKEN.match(raw))


def same(a: str, b: str) -> bool:
	return hmac.compare_digest(a.encode(), b.encode())


def invalid_link() -> ApiError:
	# One answer for unknown, expired, used and revoked links: nothing to probe.
	return ApiError(410, "link_invalid", "This link is invalid or has expired")


def issue(
	purpose: str,
	ttl: timedelta,
	*,
	user: str | None = None,
	email: str | None = None,
	payload: dict | None = None,
) -> str:
	"""Create a single-use token; earlier pending tokens of the same purpose and owner stop working."""
	if purpose not in PURPOSES:
		raise ValueError(purpose)
	owner = {"user": user} if user else {"email": email}
	for name in frappe.get_all(
		"Cloudy Token", filters={"purpose": purpose, "status": "pending", **owner}, pluck="name"
	):
		frappe.db.set_value("Cloudy Token", name, "status", "superseded", update_modified=False)
	raw = new_token()
	frappe.get_doc(
		{
			"doctype": "Cloudy Token",
			"purpose": purpose,
			"status": "pending",
			"user": user,
			"email": email,
			"payload": json.dumps(payload) if payload else None,
			"token_hash": hash_token(raw),
			"expires_at": now_datetime() + ttl,
		}
	).insert(ignore_permissions=True)
	return raw


def lookup(purpose: str, raw, *, lock: bool = False):
	"""Return the pending, unexpired token document for `raw`, or raise the uniform 410."""
	if not well_formed(raw):
		raise invalid_link()
	# State is judged from this (locking) read itself: a plain read later in the transaction may
	# still see the snapshot taken before a concurrent request used the token.
	lock_clause = " for update" if lock else ""
	rows = frappe.db.sql(
		"select name, status, expires_at from `tabCloudy Token` where token_hash = %s and purpose = %s"
		+ lock_clause,
		(hash_token(raw), purpose),
		as_dict=True,
	)
	if (
		not rows
		or rows[0].status != "pending"
		or not rows[0].expires_at
		or rows[0].expires_at <= now_datetime()
	):
		raise invalid_link()
	return frappe.get_doc("Cloudy Token", rows[0].name)


def mark_used(doc) -> None:
	doc.db_set({"status": "used", "used_at": now_datetime()}, update_modified=False)


def revoke_pending(user: str, purposes: tuple[str, ...] = PURPOSES) -> None:
	for name in frappe.get_all(
		"Cloudy Token",
		filters={"user": user, "status": "pending", "purpose": ["in", list(purposes)]},
		pluck="name",
	):
		frappe.db.set_value("Cloudy Token", name, "status", "revoked", update_modified=False)


def payload(doc) -> dict:
	return json.loads(doc.payload) if doc.payload else {}
