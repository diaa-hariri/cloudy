"""People recognition with support and margin, durable corrections and rated pictures (D-172).

- the former distance (0.637, SFace's 1:1 verification point), when it was stored, gives way to the new default;
- a picture the user chose earlier is kept as their choice (it now survives the trash);
- existing groups are not reorganised: checking a group is the user's choice (faces.review_person, Undo).
"""

import json

import frappe


def execute():
	from cloudy_lens import faces

	faces.ensure_rejections()
	faces.ensure_regroup()
	raw = frappe.db.get_global(faces.SETTINGS_KEY)
	if raw:
		stored = json.loads(raw)
		if abs(float(stored.get("max_distance", 0)) - 0.637) < 1e-6:
			stored.pop("max_distance")
			frappe.db.set_global(faces.SETTINGS_KEY, json.dumps(stored))
	frappe.db.sql(
		"""update `tabLens Person` set cover_manual = cover_face
		where cover_locked = 1 and ifnull(cover_manual, '') = '' and ifnull(cover_face, '') <> ''"""
	)
