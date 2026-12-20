"""Where Lens photos and videos live on disk (storage review of 2026-12-12).

Core places a photo or video under library/<account>/<YYYY>/<MM>/<DD>/ by its capture date and asks
the apps for that date (hook `cloudy_storage_date`). Lens answers with the date its timeline shows: the
file's own metadata, the owner's correction or the date the device reported. The motion video of a
Live Photo takes its still's date, so the pair stays in the same folder. When a date changes, Lens asks
Core to move the file (`relocate.request`); the move itself is crash-safe and never copies bytes.
"""

from __future__ import annotations

import frappe
from frappe.utils import now_datetime


def storage_date(blob: str | None = None, upload: str | None = None):
	if blob:
		row = frappe.db.sql(
			"""select coalesce(p.taken_at, a.taken_at) from `tabLens Asset` a
			left join `tabLens Asset` p on p.live_video = a.name and p.owner_user = a.owner_user
			where a.blob = %s order by a.creation asc limit 1""",
			blob,
		)
		if row and row[0][0]:
			return row[0][0]
	if upload and frappe.db.exists("Lens Upload", upload):
		return frappe.db.get_value("Lens Upload", upload, "taken_hint")
	return None


def blob_busy(blob: str) -> bool:
	"""A Lens worker (faces, smart search, text) is reading this file's derived images now."""
	now = now_datetime()
	return bool(
		frappe.db.sql(
			"""select 1 from `tabLens Asset` where `blob` = %(blob)s and (faces_leased_until > %(now)s
			or clip_leased_until > %(now)s or ocr_leased_until > %(now)s) limit 1""",
			{"blob": blob, "now": now},
		)
	)


def relocate_assets(names: list[str]) -> None:
	"""Ask Core to move the files of these assets (and of their Live Photo videos) if their date moved."""
	from cloudy_core.storage import relocate

	names = [n for n in names if n]
	if not names:
		return
	blobs = frappe.db.sql(
		"""select a.blob from `tabLens Asset` a where a.name in %(n)s
		union select v.blob from `tabLens Asset` a join `tabLens Asset` v on v.name = a.live_video
		where a.name in %(n)s""",
		{"n": tuple(names)},
		pluck=True,
	)
	for blob in {b for b in blobs if b}:
		relocate.request(blob)
