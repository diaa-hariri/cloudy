"""Cloudy sessions: Frappe's cookie session, bound to a device and to the account's session epoch.

A session is valid only while (checked by the request guard on every request):
- the user is enabled,
- the session's device exists, belongs to the user and is active,
- the session's epoch equals the account's current epoch (password reset, "sign out everywhere",
  deactivation and admin revocation increment it),
- Frappe's idle expiry and the absolute `session_end` (Cloudy Settings) have not passed.
Sessions are created only by Cloudy's sign-in endpoint; every other Frappe path that would create
a session is refused (see cloudy_core.guard).
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import frappe
from frappe.sessions import get_expiry_in_seconds, hash_sid
from frappe.utils import now_datetime

from cloudy_core import audit, net
from cloudy_core.identity import accounts, devices
from cloudy_core.settings import get_settings

NIL_UUID = "00000000-0000-0000-0000-000000000000"
TOUCH_INTERVAL = 300
CONFLICT_ERRORS = (1020, 1205, 1213)  # record changed since read, lock wait timeout, deadlock
START_ATTEMPTS = 3


def is_conflict(error: BaseException) -> bool:
	"""A concurrency conflict anywhere in the exception chain. Frappe wraps the driver's error
	(QueryDeadlockError), and its savepoint recovery in update_user_metadata then fails with 1305: under
	MariaDB's snapshot isolation error 1020 ends the whole transaction, savepoints included."""
	seen = 0
	while error is not None and seen < 6:
		code = error.args[0] if error.args else None
		if isinstance(code, int) and code in CONFLICT_ERRORS:
			return True
		error = error.__cause__ or error.__context__ or (code if isinstance(code, BaseException) else None)
		seen += 1
	return False


def start_retrying(user: str, device_info: dict | None):
	"""start(), again in a fresh transaction when a concurrent request of the same account (another
	device's sign-in or activity) changed the user row first. Nothing of a failed attempt remains: the
	rollback removes its rows, and cookies and audit events come after start()."""
	import random
	import time

	for attempt in range(START_ATTEMPTS):
		try:
			return start(user, device_info)
		except Exception as e:
			if attempt == START_ATTEMPTS - 1 or not is_conflict(e):
				raise
			frappe.db.rollback()
			time.sleep(random.uniform(0.02, 0.1) * (attempt + 1))
	raise AssertionError("unreachable")


def start(user: str, device_info: dict | None):
	settings = get_settings()
	device, cookie = devices.bind(user, device_info)
	if cookie and frappe.db.count("Cloudy Device", {"user": user, "name": ("!=", device.name)}):
		from cloudy_core.notifications import notify

		notify(user, "security.signin.new_device", {"device": device.label or ""}, "/account?tab=devices")
	if device.session_hash:
		drop(device.session_hash)
	account = accounts.get_account(user)
	session_end = (datetime.now(UTC) + timedelta(days=int(settings.session_max_age_days))).isoformat()

	frappe.flags.cloudy_session_creation = True
	try:
		frappe.local.login_manager.login_as(user, session_end=session_end)
	finally:
		frappe.flags.cloudy_session_creation = False

	data = frappe.session.data
	data.cloudy_device = device.name
	data.cloudy_epoch = int(account.session_epoch)
	data.cloudy_authenticated_at = now_datetime().isoformat()
	# Frappe enforces this token (X-Frappe-CSRF-Token) on every unsafe request of the session.
	data.csrf_token = frappe.generate_hash()
	frappe.local.session_obj.update(force=True)

	device.db_set(
		{
			"session_hash": hash_sid(frappe.session.sid),
			"last_seen_at": now_datetime(),
			"last_ip": net.client_ip(),
		},
		update_modified=False,
	)
	if cookie:
		devices.set_cookie(cookie)
	return device


def drop(session_hash: str) -> None:
	"""Delete one session by its stored (hashed) id, in the database and in the cache."""
	frappe.db.sql("delete from `tabSessions` where sid = %s", session_hash)
	frappe.cache.hdel("session", session_hash)


def active_hashes(user: str) -> set[str]:
	from frappe.sessions import get_expired_threshold

	rows = frappe.db.sql(
		"select sid from `tabSessions` where user = %s and lastupdate > %s", (user, get_expired_threshold())
	)
	return {row[0] for row in rows}


def end_all(user: str, reason: str, keep_current: bool = False) -> None:
	"""Invalidate every session of the user (optionally except the current one: a browser session, or the
	token family of the app making the request)."""
	from cloudy_core.identity import oauth

	epoch = accounts.bump_epoch(user)
	current = keep_current and frappe.session.user == user
	app = bool(current and getattr(frappe.local, "cloudy_app_token", None))
	keep = hash_sid(frappe.session.sid) if current and not app else None
	for (session_hash,) in frappe.db.sql("select sid from `tabSessions` where user = %s", user):
		if session_hash != keep:
			drop(session_hash)
	frappe.db.sql(
		"update `tabCloudy Device` set session_hash = null where user = %s and session_hash is not null"
		" and session_hash != %s",
		(user, keep or ""),
	)
	if keep:
		frappe.session.data.cloudy_epoch = epoch
		frappe.local.session_obj.update(force=True)
	elif app:
		oauth.carry_current(epoch)
	from cloudy_core.storage.engine import revoke_uploads

	# Uploads are bound to the epoch just replaced: stop them and release their reservations now.
	revoke_uploads(user, reason=reason)
	audit.record("session.revoked_all", subject=user, reason=reason, kept_current=bool(keep or app))


def logout() -> None:
	user = frappe.session.user
	device_id = frappe.session.data.get("cloudy_device")
	if device_id:
		frappe.db.sql("update `tabCloudy Device` set session_hash = null where name = %s", device_id)
	frappe.local.login_manager.logout()
	audit.record("auth.logout", actor=user, subject=user, device=device_id)


def problem_with_current(user: str) -> str | None:
	"""Why the current session must end, or None if it is valid."""
	data = frappe.session.data or {}
	device_id = data.get("cloudy_device")
	rows = frappe.db.sql(
		"""select u.enabled, a.session_epoch, d.status, d.user as device_user
		from `tabUser` u
		left join `tabCloudy Account` a on a.user = u.name
		left join `tabCloudy Device` d on d.name = %(device)s
		where u.name = %(user)s""",
		{"user": user, "device": device_id or NIL_UUID},
		as_dict=True,
	)
	if not rows:
		return "account_missing"
	row = rows[0]
	if not row.enabled:
		return "account_disabled"
	if not device_id:
		return "unbound_session"
	if row.status != "active" or row.device_user != user:
		return "device_revoked"
	if row.session_epoch is None or int(data.get("cloudy_epoch") or -1) != int(row.session_epoch):
		return "session_invalidated"
	# Frappe checks session_end only for cached sessions, not when it reloads one from the database.
	session_end = data.get("session_end")
	if session_end and datetime.now(UTC) > datetime.fromisoformat(session_end):
		return "session_expired"
	return None


def touch(device_id: str) -> None:
	"""Record device activity at most every few minutes."""
	marker = frappe.cache.make_key(f"cloudy:device-seen:{device_id}")
	if frappe.cache.set(marker, 1, ex=TOUCH_INTERVAL, nx=True):
		frappe.db.sql(
			"update `tabCloudy Device` set last_seen_at = %s, last_ip = %s where name = %s",
			(now_datetime(), net.client_ip(), device_id),
		)
		frappe.db.commit()


def current_view() -> dict:
	data = frappe.session.data or {}
	return {
		"device_id": data.get("cloudy_device"),
		"authenticated_at": data.get("cloudy_authenticated_at"),
		"expires_at": data.get("session_end"),
		"idle_timeout_seconds": get_expiry_in_seconds(data.get("session_expiry")),
	}
