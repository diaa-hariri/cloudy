"""Lens counters for the shell's sync indicator (cloudy_core.activity, hook `cloudy_activity`)."""

from __future__ import annotations

import frappe


def for_user(user: str) -> dict:
	preparing = frappe.db.sql(
		"""select count(*) from `tabLens Asset`
		where owner_user = %s and media_state = 'pending' and trashed = 0""",
		(user,),
	)[0][0]
	imports = frappe.db.count("Lens Import", {"target_user": user, "state": ("in", ("queued", "running"))})
	return {"lens_preparing": preparing, "lens_imports": imports}
