"""Items whose thumbnails were remade while the AI settings read stale (2026-12-15) were never queued for faces,
smart search or duplicates; each enabled service now queues every eligible item it has not examined (never the
finished ones). OCR gets three threads (and three CPUs in Production). Results are kept."""

import frappe
from frappe.cache_manager import clear_defaults_cache


def execute():
	clear_defaults_cache("__global")
	from cloudy_lens import clip, faces, ocr

	if faces.settings()["enabled"]:
		print("cloudy: faces queued:", faces.queue())
	if clip.settings()["enabled"]:
		print("cloudy: smart search queued:", clip.queue())
	if ocr.settings()["enabled"]:
		print("cloudy: ocr queued:", ocr.queue())
		if ocr.settings()["threads"] < 3:
			ocr.save_settings({"threads": 3})
	frappe.db.sql(
		"""update `tabLens Asset` set dup_state = 'pending'
		where clip_state = 'done' and dup_state is null and trashed = 0 and hidden = 0 and locked = 0"""
	)
	print("cloudy: duplicates to examine:", frappe.db.count("Lens Asset", {"dup_state": "pending"}))
