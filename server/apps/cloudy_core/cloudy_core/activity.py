"""What the server is doing for one user, for the shell's connection and sync indicator.

The web app combines this with what only the client knows (whether the server answers, its own uploads
in progress). Apps add their own counters through the `cloudy_activity` hook: a list of dotted paths to
functions `(user) -> dict` (for example Lens: imports running, photos whose previews are being prepared).
Each counter is a plain number so clients can show "nothing in progress" only when every one is zero.
"""

from __future__ import annotations

import frappe
from frappe.utils import now_datetime

from cloudy_core.timeutil import to_iso


def for_user(user: str) -> dict:
	from cloudy_core.storage import status

	try:
		ready = bool(status().get("ready"))
	except Exception:
		ready = False
	counters: dict[str, int] = {}
	for path in frappe.get_hooks("cloudy_activity"):
		try:
			counters.update({k: int(v) for k, v in frappe.get_attr(path)(user).items()})
		except Exception:
			frappe.log_error(title=f"Cloudy activity provider {path} failed")
	return {"server_time": to_iso(now_datetime()), "storage_ready": ready, "counters": counters}
