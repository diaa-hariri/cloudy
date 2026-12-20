"""Registry of Cloudy apps shown in the launcher, and whether each is turned on for this installation (D-189).

Apps declare themselves through the `cloudy_apps` hook, so the core never imports them. Each app has one role
that grants access to it, and a site-wide switch set by administrators in Settings > Applications. A person can
use an app when the app is on AND they hold its role: the router checks both for every route of the app, so
turning an app off cuts its API (and every client) without touching its data.

The switch is a row in `cloudy_app_state`; an app with no row uses its registry default (`default_enabled`:
Lens and Drive on, apps added later off), so existing installations keep their apps and new ones start off.
"""

from __future__ import annotations

import frappe
from frappe.utils import now_datetime

STATE = "cloudy_app_state"
CACHE_KEY = "cloudy_app_state"


def registry() -> list[dict]:
	apps = []
	for entry in frappe.get_hooks("cloudy_apps"):
		if isinstance(entry, dict) and {"id", "name", "role", "path"} <= entry.keys():
			apps.append(dict(entry))
	return sorted(apps, key=lambda a: a.get("order", 100))


def app_role(app_id: str) -> str | None:
	for app in registry():
		if app["id"] == app_id:
			return app["role"]
	return None


def app_ids() -> list[str]:
	return [app["id"] for app in registry()]


def ensure_table() -> None:
	frappe.db.sql_ddl(
		f"""create table if not exists `{STATE}` (
			app varchar(32) character set ascii not null primary key,
			enabled tinyint not null,
			changed_by varchar(140) null,
			changed_at datetime(6) null
		) engine=InnoDB default charset=utf8mb4 collate=utf8mb4_unicode_ci"""
	)


def _rows() -> dict[str, dict]:
	cached = frappe.cache.get_value(CACHE_KEY)
	if isinstance(cached, dict):
		return cached
	ensure_table()
	rows = {
		r.app: {"enabled": bool(r.enabled), "changed_by": r.changed_by, "changed_at": r.changed_at}
		for r in frappe.db.sql(f"select app, enabled, changed_by, changed_at from `{STATE}`", as_dict=True)
	}
	# Short expiry as well as invalidation on change: a value refilled by a concurrent request before the
	# writer commits can only last a few seconds.
	frappe.cache.set_value(CACHE_KEY, rows, expires_in_sec=10)
	return rows


def states() -> dict[str, bool]:
	"""Every registered app: on or off for this installation."""
	rows = _rows()
	return {
		a["id"]: rows[a["id"]]["enabled"] if a["id"] in rows else bool(a.get("default_enabled", False))
		for a in registry()
	}


def enabled(app_id: str) -> bool:
	return states().get(app_id, False)


def details() -> list[dict]:
	rows = _rows()
	on = states()
	out = []
	for a in registry():
		row = rows.get(a["id"], {})
		out.append(
			{
				"id": a["id"],
				"name": a["name"],
				"path": a["path"],
				"enabled": on[a["id"]],
				"changed_by": row.get("changed_by"),
				"changed_at": row.get("changed_at"),
			}
		)
	return out


def set_enabled(actor: str, app_id: str, on: bool) -> dict:
	"""Turn an app on or off for everyone (administrators; audited). Nothing is deleted or moved: the app's
	routes refuse requests while it is off, its scheduled work and notifications pause, and turning it on
	again gives access back to everyone who holds its role."""
	from cloudy_core import audit
	from cloudy_core.api.router import ApiError

	if app_id not in app_ids():
		raise ApiError(404, "not_found", "No such app")
	ensure_table()
	before = enabled(app_id)
	frappe.db.sql(
		f"""insert into `{STATE}` (app, enabled, changed_by, changed_at) values (%s, %s, %s, %s)
		on duplicate key update enabled = values(enabled), changed_by = values(changed_by),
		changed_at = values(changed_at)""",
		(app_id, 1 if on else 0, actor, now_datetime()),
	)
	frappe.cache.delete_value(CACHE_KEY)
	frappe.db.after_commit.add(lambda: frappe.cache.delete_value(CACHE_KEY))
	if before != bool(on):
		audit.record("app.enabled" if on else "app.disabled", actor=actor, subject=app_id)
		frappe.publish_realtime(
			"cloudy_apps_changed", {"app": app_id, "enabled": bool(on)}, after_commit=True
		)
	return next(d for d in details() if d["id"] == app_id)


def access_for(user: str) -> dict[str, bool]:
	"""What `user` can open: the app is on and they hold its role."""
	roles = set(frappe.get_roles(user)) if user and user != "Guest" else set()
	on = states()
	return {app["id"]: on[app["id"]] and app["role"] in roles for app in registry()}


def when_enabled(app_id: str):
	"""Decorator for an app's scheduled work: skipped while the app is off (D-189). Work a person explicitly
	asked for (a bulk deletion in progress, account deletion) is not decorated and always completes."""
	import functools

	def wrap(fn):
		@functools.wraps(fn)
		def run(*args, **kwargs):
			if not enabled(app_id):
				return None
			return fn(*args, **kwargs)

		return run

	return wrap
