"""Shared storage for Lens and Drive.

Cloudy Core owns every storage decision (reservations, upload sessions, blobs, references, garbage
collection) in MariaDB; the transfer service (`transfer/`, Go) owns the bytes on the guarded external
volume and asks Core through the internal API (`cloudy_core.api.internal`). Core never touches the
storage filesystem.
"""

from datetime import timedelta

import frappe
from frappe.utils import get_datetime, now_datetime

VOLUME = "primary"
# A volume report older than this is treated as "storage unavailable" (the transfer service reports
# every 30 s), so Core fails closed when the transfer service or the disk disappears.
VOLUME_REPORT_MAX_AGE = timedelta(seconds=120)


def volume_state() -> dict:
	row = frappe.db.get_value(
		"Cloudy Storage Volume",
		VOLUME,
		[
			"ready",
			"writable",
			"reason",
			"free_bytes",
			"total_bytes",
			"floor_bytes",
			"used_bytes",
			"fs_reserved_bytes",
			"checked_at",
			"storage_id",
		],
		as_dict=True,
	)
	if not row:
		return {"ready": False, "writable": False, "reason": "storage_not_reported"}
	fresh = bool(row.checked_at) and now_datetime() - get_datetime(row.checked_at) <= VOLUME_REPORT_MAX_AGE
	reason = row.reason or None
	if not fresh:
		reason = "storage_report_stale"
	return {
		"ready": bool(row.ready) and fresh,
		"writable": bool(row.writable) and fresh,
		"reason": reason,
		"free_bytes": row.free_bytes,
		"total_bytes": row.total_bytes,
		"floor_bytes": row.floor_bytes,
		"used_bytes": row.used_bytes,
		"fs_reserved_bytes": row.fs_reserved_bytes,
		"checked_at": row.checked_at,
		"storage_id": row.storage_id,
	}


def status() -> dict:
	"""Public summary used by settings, discovery and the app status routes."""
	v = volume_state()
	return {"configured": True, "ready": v["ready"], "writable": v["writable"], "reason": v["reason"]}
