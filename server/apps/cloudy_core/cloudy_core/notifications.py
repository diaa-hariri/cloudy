"""In-app notifications: one row per user and event (Cloudy Notification), shared by the web app and the
future native apps through the API (cloudy_core.api.notifications).

- `notify()` is the only way to create one. Each kind belongs to a category the user can switch off
  (security notices cannot be switched off). Rows store the kind and its parameters; clients render the
  text in the user's language, and `title`/`body` keep an English fallback for other consumers.
- Coalescing: a notification with a `group_key` that is still unread and younger than COALESCE_HOURS is
  updated instead of duplicated (its count and parameters change and it moves to the top).
- Delivery: after the transaction commits, the user's open sessions receive a `cloudy_notification`
  event over Frappe's socket.io (user room) with the new unread count; clients also poll as a fallback.
- Lock screen: when push is set up (cloudy_core.push), the same event also goes to the person's registered
  iPhones as a privacy-safe APNs alert (kind only).
- Retention (daily): read notifications are deleted after READ_DAYS, all after KEEP_DAYS, and each user
  keeps at most PER_USER_LIMIT rows.
Notification texts never carry secrets, file contents, OCR text or face data: only names the user can
already see (an album or folder name, a person who shared something, a device name).
"""

from __future__ import annotations

import json
from datetime import timedelta

import frappe
from frappe.utils import add_to_date, get_datetime, now_datetime

from cloudy_core import push
from cloudy_core.timeutil import to_iso

DOCTYPE = "Cloudy Notification"
CATEGORIES = (
	"transfers",
	"sharing",
	"memories",
	"processing",
	"storage",
	"security",
	"system",
	# Basket, Agenda, Tempo (D-190): one switch per app, as in the design.
	"lists",
	"appointments",
	"reminders",
)
ALWAYS_ON = frozenset({"security"})
COALESCE_HOURS = 6
READ_DAYS = 30
KEEP_DAYS = 90
PER_USER_LIMIT = 500
REALTIME_EVENT = "cloudy_notification"

# kind -> (category, app, English title, English body). Parameters are filled with str.format_map.
KINDS: dict[str, tuple[str, str, str, str]] = {
	"lens.import.completed": (
		"transfers",
		"lens",
		"Import finished",
		"{count} photos and videos were added to Lens.",
	),
	"lens.import.failed": (
		"transfers",
		"lens",
		"Import stopped",
		"The import into Lens stopped before the end.",
	),
	"lens.upload.completed": (
		"transfers",
		"lens",
		"Upload finished",
		"{count} photos and videos were added to Lens.",
	),
	"drive.upload.completed": ("transfers", "drive", "Upload finished", "{count} files were added to Drive."),
	# Scanned documents (D-174): a name was proposed from the content, or applied in automatic mode.
	"drive.scan.name_suggested": (
		"processing",
		"drive",
		"Name suggested for a scan",
		"“{before}” could be named “{name}”.",
	),
	"drive.scan.renamed": (
		"processing",
		"drive",
		"Scan named",
		"“{before}” is now “{name}”.",
	),
	# A People group check the user started finished (faces taken out of the group, or nothing to change).
	"lens.people.check_changed": (
		"processing",
		"lens",
		"Group check finished",
		"Faces that did not match were taken out of the group. You can undo it from the person's page.",
	),
	"lens.people.check_clean": (
		"processing",
		"lens",
		"Group check finished",
		"Every face matches this person; nothing was changed.",
	),
	"drive.share.received": (
		"sharing",
		"drive",
		"{owner} shared “{name}”",
		"You can now open it in Drive, under Shared.",
	),
	"lens.album.shared": (
		"sharing",
		"lens",
		"{owner} shared an album",
		"“{album}” is now in your Lens albums.",
	),
	"lens.partner.shared": (
		"sharing",
		"lens",
		"{owner} shares their photos with you",
		"You can now see their library in Lens, under Sharing.",
	),
	"security.signin.new_device": (
		"security",
		"cloudy",
		"New sign-in",
		"Your account was signed in on {device}.",
	),
	"security.password.changed": (
		"security",
		"cloudy",
		"Password changed",
		"Your password was changed and your other devices were signed out.",
	),
	"security.two_factor.enabled": (
		"security",
		"cloudy",
		"Two-factor authentication on",
		"Sign-in now asks for a code from your authenticator app.",
	),
	"security.two_factor.disabled": (
		"security",
		"cloudy",
		"Two-factor authentication off",
		"Sign-in no longer asks for a code.",
	),
	"storage.quota.warning": (
		"storage",
		"cloudy",
		"Storage almost full",
		"You are using {percent}% of your storage.",
	),
	# Basket, Agenda, Tempo (D-190). The push payload names the kind only (push.py); these texts stay in
	# the notification centre of the person's own account.
	"basket.list.shared": ("lists", "basket", "{owner} shared a list with you", "“{list}” is now in Basket."),
	"basket.items.added": ("lists", "basket", "{who} added to “{list}”", "{count} items were added."),
	"basket.shopping.started": (
		"lists",
		"basket",
		"{who} is doing the shopping",
		"“{list}”: {count} to buy.",
	),
	"agenda.event.reminder": ("appointments", "agenda", "{title}", "Starts at {start}."),
	"agenda.event.shared": ("appointments", "agenda", "{owner} added you to “{title}”", "On {start}."),
	"tempo.item.reminder": ("reminders", "tempo", "{title}", "Due on {due}."),
	"tempo.item.shared": ("reminders", "tempo", "{owner} shared “{title}” with you", "Due on {due}."),
}


class _Missing(dict):
	def __missing__(self, key):
		return "…"


def _english(kind: str, params: dict) -> tuple[str, str]:
	_category, _app, title, body = KINDS[kind]
	values = _Missing({k: str(v) for k, v in params.items()})
	return title.format_map(values)[:200], body.format_map(values)


# --- preferences ----------------------------------------------------------------------------------------


def preferences(user: str) -> dict:
	raw = frappe.db.get_value("Cloudy Account", {"user": user}, "notification_prefs")
	try:
		stored = json.loads(raw) if raw else {}
	except ValueError:
		stored = {}
	return {c: (True if c in ALWAYS_ON else bool(stored.get(c, True))) for c in CATEGORIES}


def available_categories(user: str | None = None) -> list[str]:
	"""Categories that have at least one kind of notification: the others are not offered as switches (their
	stored preference is kept for when they get one). With `user`, only kinds of apps they can use count, so
	Basket, Agenda and Tempo switches appear only to their users (D-190)."""
	allowed = None
	if user:
		from cloudy_core.apps import access_for

		allowed = {a for a, ok in access_for(user).items() if ok} | {"cloudy"}
	used = {c for c, app, *_ in KINDS.values() if allowed is None or app in allowed} | ALWAYS_ON
	return [c for c in CATEGORIES if c in used]


def set_preferences(user: str, changes: dict) -> dict:
	from cloudy_core.identity import accounts

	prefs = preferences(user)
	for key, value in changes.items():
		if key in CATEGORIES and key not in ALWAYS_ON:
			prefs[key] = bool(value)
	account = accounts.get_account(user)
	account.db_set("notification_prefs", json.dumps(prefs, sort_keys=True), update_modified=False)
	return prefs


# --- creating -------------------------------------------------------------------------------------------


def notify(
	user: str,
	kind: str,
	params: dict | None = None,
	link: str | None = None,
	group_key: str | None = None,
	add: int = 1,
) -> str | None:
	"""Creates (or coalesces into) a notification for `user`. Returns its id, or None when the user has
	switched the category off or is not a Cloudy user. Never raises for a notification problem: the
	action that caused it must not fail because of it."""
	try:
		return _notify(user, kind, params or {}, link, group_key, add)
	except Exception:
		frappe.log_error(title=f"Cloudy notification {kind} failed")
		return None


def _notify(user, kind, params, link, group_key, add):
	if kind not in KINDS or not user or user in ("Guest", "Administrator"):
		return None
	category, app, *_ = KINDS[kind]
	if not preferences(user).get(category, True):
		return None
	if app != "cloudy":
		from cloudy_core.apps import access_for

		if not access_for(user).get(app, False):
			return None  # the app is off, or the person no longer has it
	if link and not link.startswith("/"):
		link = None
	now = now_datetime()
	if group_key:
		since = add_to_date(now, hours=-COALESCE_HOURS)
		existing = frappe.db.sql(
			f"""select name, `count`, params from `tab{DOCTYPE}`
			where user = %s and group_key = %s and read_at is null and creation >= %s
			order by modified desc limit 1 for update""",
			(user, group_key, since),
			as_dict=True,
		)
		if existing:
			row = existing[0]
			count = int(row["count"] or 1) + add
			merged = {**json.loads(row["params"] or "{}"), **params}
			if "count" in params:
				merged["count"] = int(json.loads(row["params"] or "{}").get("count", 0)) + int(
					params["count"]
				)
			title, body = _english(kind, merged)
			frappe.db.set_value(
				DOCTYPE,
				row["name"],
				{"count": count, "params": json.dumps(merged), "title": title, "body": body, "link": link},
			)
			_publish(user)
			push.queue(user, row["name"], kind, category, link, group_key)
			return row["name"]
	title, body = _english(kind, params)
	doc = frappe.get_doc(
		{
			"doctype": DOCTYPE,
			"user": user,
			"category": category,
			"kind": kind,
			"app": app,
			"title": title,
			"body": body,
			"params": json.dumps(params),
			"link": link,
			"group_key": group_key,
			"count": add,
		}
	).insert(ignore_permissions=True)
	_publish(user)
	push.queue(user, doc.name, kind, category, link, group_key)
	return doc.name


def _publish(user: str) -> None:
	frappe.publish_realtime(REALTIME_EVENT, {"unread": unread_count(user)}, user=user, after_commit=True)


# --- reading and changing -------------------------------------------------------------------------------


def view(r) -> dict:
	try:
		params = json.loads(r.params or "{}")
	except ValueError:
		params = {}
	return {
		"id": r.name,
		"kind": r.kind,
		"category": r.category,
		"app": r.app,
		"title": r.title,
		"body": r.body,
		"params": params,
		"link": r.link,
		"count": int(r.count or 1),
		"read": bool(r.read_at),
		"created_at": to_iso(r.creation),
		"updated_at": to_iso(r.modified),
	}


def unread_count(user: str) -> int:
	return int(frappe.db.count(DOCTYPE, {"user": user, "read_at": ("is", "not set")}))


def list_for(
	user: str,
	limit: int = 30,
	before: str | None = None,
	unread_only: bool = False,
	category: str | None = None,
) -> dict:
	"""Newest first (by last update), paged with `before` = the `updated_at`|`id` cursor of the last row."""
	conditions = ["user = %(user)s"]
	values: dict = {"user": user, "limit": limit + 1}
	if unread_only:
		conditions.append("read_at is null")
	if category:
		conditions.append("category = %(category)s")
		values["category"] = category
	if before:
		try:
			at, _, name = before.partition("|")
			values["at"], values["name"] = get_datetime(at), name
			conditions.append("(modified < %(at)s or (modified = %(at)s and name < %(name)s))")
		except Exception:
			pass
	rows = frappe.db.sql(
		f"""select name, kind, category, app, title, body, params, link, `count`, read_at, creation, modified
		from `tab{DOCTYPE}` where {" and ".join(conditions)}
		order by modified desc, name desc limit %(limit)s""",
		values,
		as_dict=True,
	)
	more = len(rows) > limit
	rows = rows[:limit]
	next_cursor = f"{rows[-1].modified.isoformat()}|{rows[-1].name}" if more and rows else None
	return {"items": [view(r) for r in rows], "unread": unread_count(user), "next": next_cursor}


def set_read(user: str, name: str, read: bool) -> dict | None:
	row = frappe.db.get_value(DOCTYPE, {"name": name, "user": user}, "name")
	if not row:
		return None
	frappe.db.set_value(DOCTYPE, name, "read_at", now_datetime() if read else None, update_modified=False)
	_publish(user)
	return view(frappe.db.get_value(DOCTYPE, name, "*", as_dict=True))


def read_all(user: str, category: str | None = None) -> int:
	conditions = "user = %s and read_at is null" + (" and category = %s" if category else "")
	args = (user, *((category,) if category else ()))
	changed = frappe.db.sql(f"select count(*) from `tab{DOCTYPE}` where {conditions}", args)[0][0]
	if changed:
		frappe.db.sql(f"update `tab{DOCTYPE}` set read_at = %s where {conditions}", (now_datetime(), *args))
		_publish(user)
	return int(changed)


def delete(user: str, name: str) -> bool:
	if not frappe.db.get_value(DOCTYPE, {"name": name, "user": user}, "name"):
		return False
	frappe.db.delete(DOCTYPE, {"name": name, "user": user})
	_publish(user)
	return True


def delete_all_for(user: str) -> None:
	"""Account deletion."""
	frappe.db.delete(DOCTYPE, {"user": user})


# --- retention (daily) ----------------------------------------------------------------------------------


def purge() -> None:
	now = now_datetime()
	frappe.db.sql(
		f"delete from `tab{DOCTYPE}` where read_at is not null and read_at < %s",
		(now - timedelta(days=READ_DAYS),),
	)
	frappe.db.sql(f"delete from `tab{DOCTYPE}` where modified < %s", (now - timedelta(days=KEEP_DAYS),))
	for (user,) in frappe.db.sql(
		f"select user from `tab{DOCTYPE}` group by user having count(*) > %s", (PER_USER_LIMIT,)
	):
		cutoff = frappe.db.sql(
			f"select modified from `tab{DOCTYPE}` where user = %s order by modified desc limit 1 offset %s",
			(user, PER_USER_LIMIT - 1),
		)
		if cutoff:
			frappe.db.sql(
				f"delete from `tab{DOCTYPE}` where user = %s and modified < %s", (user, cutoff[0][0])
			)
	frappe.db.commit()
