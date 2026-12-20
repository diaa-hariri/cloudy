"""Account deletion (self-service from Settings, or by an administrator), as published on the public
website's account deletion page:

1. `schedule()`: the account is disabled at once (every session ends) and its deletion is due after
   GRACE_DAYS. The last active administrator cannot be deleted. The protected break-glass Administrator
   is never deleted.
2. During the grace period an administrator can `cancel()`: the account is enabled again, nothing lost.
3. `purge_due()` (hourly): each installed app deletes the account's data through the
   `cloudy_account_purge` hook (Lens: photos, faces, albums, people...; Drive: files, versions, shares...),
   then Core removes share links, devices, tokens, uploads, storage references, notifications, the Cloudy
   account and the Frappe user. Stored bytes no other reference uses are removed by storage GC.
The security log keeps the events about the account (its retention applies), including the deletion.
"""

from __future__ import annotations

from datetime import timedelta

import frappe
from frappe.utils import now_datetime

from cloudy_core import audit
from cloudy_core.api.router import ApiError
from cloudy_core.identity import accounts, devices
from cloudy_core.timeutil import to_iso

GRACE_DAYS = 7
PROTECTED = frozenset({"Administrator", "Guest"})

# Rows that only make sense with the account: deleted. (doctype, field)
CORE_ROWS = (
	("Cloudy Share Link", "owner_user"),
	("Cloudy Notification", "user"),
	("Cloudy Push Token", "user"),
	("Cloudy Token", "user"),
	("Cloudy App Token", "user"),
	("Cloudy Upload Session", "user"),
	("Cloudy Storage Reservation", "user"),
	("Cloudy Device", "user"),
)
# References to the person in other people's records: cleared, the records stay.
CORE_MENTIONS = (
	("Cloudy Invitation", "invited_by"),
	("Cloudy Invitation", "accepted_by"),
	("Cloudy Invitation", "revoked_by"),
)


def status(user: str) -> dict | None:
	row = frappe.db.get_value(
		"Cloudy Account", {"user": user}, ["deletion_due_at", "deletion_requested_by"], as_dict=True
	)
	if not row or not row.deletion_due_at:
		return None
	return {
		"due_at": to_iso(frappe.utils.get_datetime(row.deletion_due_at)),
		"requested_by_admin": row.deletion_requested_by not in (None, user),
	}


def _is_admin(user: str) -> bool:
	roles = set(frappe.get_roles(user))
	return bool(roles & {accounts.ROLE_ADMIN, "System Manager"})


def _other_active_admins(user: str) -> int:
	return int(
		frappe.db.sql(
			"""select count(distinct u.name) from `tabUser` u
			join `tabHas Role` r on r.parent = u.name and r.parenttype = 'User'
			where u.enabled = 1 and u.name not in ('Administrator', %s) and r.role in (%s, 'System Manager')""",
			(user, accounts.ROLE_ADMIN),
		)[0][0]
	)


def schedule(user: str, requested_by: str) -> dict:
	if user in PROTECTED or not frappe.db.exists("User", user):
		raise ApiError(403, "protected_account", "This account cannot be deleted")
	if status(user):
		raise ApiError(409, "deletion_already_scheduled", "This account is already scheduled for deletion")
	if _is_admin(user) and not _other_active_admins(user):
		raise ApiError(409, "last_admin", "The last administrator cannot be deleted")
	due = now_datetime() + timedelta(days=GRACE_DAYS)
	account = accounts.get_account(user)
	account.db_set({"deletion_due_at": due, "deletion_requested_by": requested_by}, update_modified=False)
	# Every device signed in to the account is revoked, not only its sessions: none stays listed as active.
	for name in frappe.get_all("Cloudy Device", filters={"user": user, "status": "active"}, pluck="name"):
		devices.revoke(frappe.get_doc("Cloudy Device", name), reason="account_deletion")
	accounts.set_enabled(user, False)
	audit.record("account.deletion_scheduled", actor=requested_by, subject=user, due_at=to_iso(due))
	return status(user) or {}


def cancel(user: str, cancelled_by: str) -> None:
	if not status(user):
		raise ApiError(409, "deletion_not_scheduled", "This account is not scheduled for deletion")
	account = accounts.get_account(user)
	account.db_set({"deletion_due_at": None, "deletion_requested_by": None}, update_modified=False)
	accounts.set_enabled(user, True)
	audit.record("account.deletion_cancelled", actor=cancelled_by, subject=user)


def purge_due() -> None:
	"""Scheduled (hourly): delete the accounts whose grace period is over, one transaction each."""
	# Explicit SQL on purpose: Frappe's get_all turns `<=` on a date into
	# IFNULL(field, '0001-01-01') <= value, which matched every account without a deletion date
	# (incident of 2026-12-07, D-109).
	due = frappe.db.sql_list(
		"""select user from `tabCloudy Account`
		where deletion_due_at is not null and deletion_due_at <= %s""",
		(now_datetime(),),
	)
	for user in due:
		try:
			purge(user)
			frappe.db.commit()
		except Exception:
			frappe.db.rollback()
			frappe.log_error(title="Cloudy account deletion failed")


def purge(user: str) -> None:
	if user in PROTECTED:
		return
	# Second, independent check: only a disabled account whose scheduled date has passed is deleted.
	row = frappe.db.get_value("Cloudy Account", {"user": user}, ["deletion_due_at"], as_dict=True)
	due_at = row and row.deletion_due_at and frappe.utils.get_datetime(row.deletion_due_at)
	if not due_at or due_at > now_datetime():
		raise RuntimeError("account deletion is not due")
	if frappe.db.get_value("User", user, "enabled"):
		raise RuntimeError("account scheduled for deletion is still enabled")
	for path in frappe.get_hooks("cloudy_account_purge"):
		frappe.get_attr(path)(user)
	from cloudy_core.storage import engine

	for ref in frappe.get_all("Cloudy Object Ref", filters={"user": user}, pluck="name"):
		engine.drop_ref(user, ref)
	for doctype, field in CORE_ROWS:
		frappe.db.delete(doctype, {field: user})
	for doctype, field in CORE_MENTIONS:
		frappe.db.sql(f"update `tab{doctype}` set `{field}` = null where `{field}` = %s", (user,))
	frappe.db.delete("Cloudy Account", {"user": user})
	frappe.delete_doc("User", user, ignore_permissions=True, force=True, delete_permanently=True)
	audit.record("account.deleted", actor="Administrator", subject=user)
	audit.flush()
