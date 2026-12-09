"""Recovery of stored files that lost every reference (incident of 2026-12-07).

`adopt_unreferenced(user)` lists, and with `apply=True` places, each of the user's stored files that no
reference uses but garbage collection has not taken yet, as a file in the user's "Recovered items"
folder. Nothing is deleted or moved on disk; the owner reviews the files and deletes what is not needed.
The original names are gone with the deleted records, so a file is named after its upload date and type.
"""

from __future__ import annotations

import mimetypes

import frappe
from cloudy_core import audit
from cloudy_core.storage import engine
from frappe.utils import get_datetime

from cloudy_drive import drive

EXTENSIONS = {"image/heic": ".heic", "image/heif": ".heif", "image/jpeg": ".jpg", "text/plain": ".txt"}


def _name(row: dict, n: int) -> str:
	ct = (row.content_type or "").lower()
	ext = EXTENSIONS.get(ct) or mimetypes.guess_extension(ct) or ""
	return f"Recovered {get_datetime(row.creation):%Y-%m-%d} {n:02d}{ext}"


def adopt_unreferenced(user: str, apply: bool = False) -> list[dict]:
	rows = engine.unreferenced_blobs(user)
	plan = [{"blob": r.name, "size": int(r.size), "name": _name(r, n)} for n, r in enumerate(rows, 1)]
	if not apply:
		return plan
	for item, row in zip(plan, rows, strict=True):
		try:
			folder = drive.recovered_folder(user)
			ref = engine.adopt_blob(user, row.name, "drive", item["name"], row.content_type)
			item["node"] = drive.attach(user, user, folder.name, None, item["name"], ref, "rename")
			audit.flush()
			frappe.db.commit()
		except Exception as e:
			frappe.db.rollback()
			item["error"] = getattr(e, "code", type(e).__name__)
	return plan
