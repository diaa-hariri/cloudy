"""Registry of Cloudy apps shown in the launcher.

Lens and Drive declare themselves through the `cloudy_apps` hook, so the core never imports them.
Each app has one role that grants access to it.
"""

from __future__ import annotations

import frappe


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


def access_for(user: str) -> dict[str, bool]:
	roles = set(frappe.get_roles(user)) if user and user != "Guest" else set()
	return {app["id"]: app["role"] in roles for app in registry()}
