"""Locked folder (design 34, 35; Immich's "locked folder"): photos and videos the owner keeps out of the
timeline, albums, search, people, places, memories, duplicates and shared links. They are shown only in the
locked folder, after the owner's PIN has unlocked it for the current session (browser session or app token
family). The PIN is a second gate inside a signed-in account, not encryption: files are stored like any
other (D-121).

- The PIN (4 to 6 digits) is stored as a passlib hash on the owner's Lens Locked Folder record. Setting or
  changing it asks for the account password, so a borrowed signed-in device cannot take the folder over.
- Wrong PINs are rate limited per account (5 per 15 minutes).
- An unlock lasts while the session uses it, at most IDLE_SECONDS between requests, and ends with
  "Lock", sign-out or a PIN change.
"""

from __future__ import annotations

import frappe
from cloudy_core.api.router import ApiError
from frappe.sessions import hash_sid
from frappe.utils import cint, now_datetime
from frappe.utils.password import passlibctx

IDLE_SECONDS = 15 * 60
PIN_FAILURES, PIN_WINDOW = 5, 15 * 60
UNLOCK_PREFIX = "cloudy:lens-unlocked:"


def _invalid(field: str, message: str) -> ApiError:
	return ApiError(400, "validation_error", "Invalid request", errors=[{"field": field, "message": message}])


def _session_key() -> str | None:
	"""This session: the app's token family for native apps, else the browser session."""
	token = getattr(frappe.local, "cloudy_app_token", None)
	if token is not None and token.family:
		return f"app:{token.family}"
	sid = getattr(frappe.session, "sid", None)
	return hash_sid(sid) if sid and sid != "Guest" else None


def _unlock_key(user: str) -> str | None:
	session = _session_key()
	return frappe.cache.make_key(f"{UNLOCK_PREFIX}{user}:{session}") if session else None


def _record(user: str):
	return frappe.db.get_value(
		"Lens Locked Folder", user, ["name", "pin_hash", "pin_length", "pin_epoch"], as_dict=True
	)


def is_unlocked(user: str) -> bool:
	"""Whether this session unlocked the folder; each check extends the unlock by IDLE_SECONDS."""
	key, row = _unlock_key(user), _record(user)
	if not key or not row or not row.pin_hash:
		return False
	value = frappe.cache.get(key)
	if value is None or cint(value) != cint(row.pin_epoch):  # a PIN change ends every unlock
		return False
	frappe.cache.expire(key, IDLE_SECONDS)
	return True


def require_unlocked(user: str) -> None:
	if not is_unlocked(user):
		raise ApiError(403, "locked_folder_locked", "Unlock the locked folder with your PIN first")


def status(user: str) -> dict:
	row = _record(user)
	configured = bool(row and row.pin_hash)
	unlocked = configured and is_unlocked(user)
	return {
		"configured": configured,
		"pin_length": cint(row.pin_length) if configured else None,
		"unlocked": unlocked,
		# How many items it holds is shown only once it is open.
		"count": frappe.db.count("Lens Asset", {"owner_user": user, "locked": 1, "hidden": 0, "trashed": 0})
		if unlocked
		else None,
	}


def set_pin(user: str, pin: str, password: str) -> dict:
	"""Set or change the PIN; the account password confirms it is the owner."""
	from cloudy_core import audit, ratelimit
	from cloudy_core.identity import credentials

	pin = (pin or "").strip()
	if not pin.isdigit() or not 4 <= len(pin) <= 6:
		raise _invalid("pin", "4 to 6 digits")
	try:
		ratelimit.hit("lens-pin-password", user, PIN_FAILURES, PIN_WINDOW)
	except ratelimit.RateLimited as e:
		raise ApiError(
			429, "rate_limited", "Too many attempts", headers={"Retry-After": str(e.retry_after)}
		) from None
	if not credentials.verify_user(user, password or ""):
		raise ApiError(403, "password_incorrect", "The password is not correct")
	ratelimit.reset("lens-pin-password", user)
	row = _record(user)
	values = {"pin_hash": passlibctx.hash(pin), "pin_length": len(pin), "pin_set_at": now_datetime()}
	if row:
		values["pin_epoch"] = cint(row.pin_epoch) + 1
		frappe.db.set_value("Lens Locked Folder", user, values)
	else:
		frappe.get_doc({"doctype": "Lens Locked Folder", "user": user, "pin_epoch": 1, **values}).insert(
			ignore_permissions=True
		)
	audit.record("lens.locked_folder.pin_set", subject=user, changed=bool(row and row.pin_hash))
	_grant(user)
	return status(user)


def _grant(user: str) -> None:
	key = _unlock_key(user)
	if key:
		frappe.cache.set(
			key, cint(frappe.db.get_value("Lens Locked Folder", user, "pin_epoch")), ex=IDLE_SECONDS
		)


def unlock(user: str, pin: str) -> dict:
	from cloudy_core import audit, ratelimit

	row = _record(user)
	if not row or not row.pin_hash:
		raise ApiError(409, "locked_folder_not_set_up", "Choose a PIN for the locked folder first")
	used, retry = ratelimit.count("lens-pin", user)
	if used >= PIN_FAILURES:
		raise ApiError(429, "rate_limited", "Too many attempts", headers={"Retry-After": str(max(retry, 1))})
	try:
		ok = passlibctx.verify((pin or "").strip(), row.pin_hash)
	except ValueError, TypeError:
		ok = False
	if not ok:
		try:
			ratelimit.hit("lens-pin", user, PIN_FAILURES, PIN_WINDOW)
		except ratelimit.RateLimited:
			pass
		left = max(PIN_FAILURES - ratelimit.count("lens-pin", user)[0], 0)
		audit.record("lens.locked_folder.unlock", "denied", subject=user)
		raise ApiError(403, "pin_incorrect", "The PIN is not correct", attempts_left=left)
	ratelimit.reset("lens-pin", user)
	_grant(user)
	return status(user)


def lock(user: str) -> dict:
	key = _unlock_key(user)
	if key:
		frappe.cache.delete(key)
	return status(user)


def move(user: str, ids: list[str], into: bool) -> int:
	"""Move the caller's photos and videos into the locked folder (a PIN must exist) or back out (the
	folder must be unlocked). Live Photo motion parts follow their photo. Moving in takes items out of
	stacks, revokes the share links that point at them, and lets album and person covers choose again."""
	from cloudy_core import audit, links

	from cloudy_lens import discover, dupes, faces, stacks

	if not ids:
		return 0
	if len(ids) > 1000:
		raise _invalid("ids", "at most 1000 items")
	if into:
		if not status(user)["configured"]:
			raise ApiError(409, "locked_folder_not_set_up", "Choose a PIN for the locked folder first")
	else:
		require_unlocked(user)
	rows = frappe.db.sql(
		"""select name, live_video, stack, locked from `tabLens Asset`
		where owner_user = %s and name in %s and hidden = 0 and trashed = 0 for update""",
		(user, tuple(set(ids))),
		as_dict=True,
	)
	if len(rows) != len(set(ids)):
		raise ApiError(404, "not_found", "Not found")
	targets = [r for r in rows if bool(r.locked) != into]
	if not targets:
		return 0
	names = [r.name for r in targets] + [r.live_video for r in targets if r.live_video]
	if into:
		for r in targets:
			if r.stack:
				stacks.remove(user, r.stack, [r.name])
			links.revoke_for_target("lens_asset", r.name, "locked")
		frappe.db.sql(
			"update `tabLens Album` set cover_asset = null where cover_asset in %s", (tuple(names),)
		)
		frappe.db.sql(
			"""update `tabLens Person` p join `tabLens Face` f on f.name = p.cover_face
			set p.cover_locked = 0 where p.owner_user = %s and f.asset in %s""",
			(user, tuple(names)),
		)
	frappe.db.sql(
		"update `tabLens Asset` set locked = %s where owner_user = %s and name in %s",
		(1 if into else 0, user, tuple(names)),
	)
	faces.update_covers(user)
	dupes.schedule(user)  # locked items leave their duplicate groups; moved-out ones are compared again
	discover.changed(user)
	audit.record(
		"lens.locked_folder.moved_in" if into else "lens.locked_folder.moved_out",
		subject=user,
		count=len(targets),
	)
	return len(targets)


def delete(user: str, ids: list[str]) -> int:
	"""Delete locked items forever (the trash would show them outside the folder)."""
	from cloudy_lens import lens

	require_unlocked(user)
	if not ids:
		return 0
	rows = frappe.db.sql(
		"select name from `tabLens Asset` where owner_user = %s and name in %s and locked = 1 and hidden = 0",
		(user, tuple(set(ids))),
	)
	if len(rows) != len(set(ids)):
		raise ApiError(404, "not_found", "Not found")
	names = [r[0] for r in rows]
	# Straight from the folder to deletion (motion parts follow in lens.apply).
	frappe.db.sql(
		"update `tabLens Asset` set trashed = 1, trashed_at = %s where owner_user = %s and name in %s",
		(now_datetime(), user, tuple(names)),
	)
	return lens.apply(user, names, "delete")


def forget_user(user: str) -> None:
	"""Account deletion: the PIN record goes with the account."""
	frappe.db.delete("Lens Locked Folder", {"name": user})
