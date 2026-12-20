"""Lens service settings kept as Frappe globals."""

import frappe
from frappe.cache_manager import clear_defaults_cache


def save(key: str, value: str) -> None:
	"""Store a setting and make every process read it once committed. Frappe clears its defaults cache when the
	value is written, before the commit: a worker reading in between caches the old value again, with no expiry
	(Production 2026-12-15: faces, smart search and OCR stayed off after `ml on`). So it is cleared again after
	the commit."""
	frappe.db.set_global(key, value)
	frappe.db.after_commit.add(lambda: clear_defaults_cache("__global"))
