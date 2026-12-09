"""Explore and search: the OCR table, text recognition queued once for existing photos (new photos are
queued when their previews are made), and descriptions taken over from files that carry one (cameras'
boilerplate such as "OLYMPUS DIGITAL CAMERA" is not a description)."""

import json
import re

import frappe

from cloudy_lens import ocr

BOILERPLATE = re.compile(
	r"(digital camera|^dsc|^sony dsc|^default$|^image$|^picture$|^photo$|^untitled|^\W*$)", re.I
)


def execute():
	ocr.ensure_table()
	ocr.queue(missing_only=True)
	rows = frappe.db.sql(
		"""select a.name, m.exif from `tabLens Asset` a join `tabCloudy Media Item` m on m.name = a.`blob`
		where coalesce(a.description, '') = '' and m.exif like '%%"description"%%'""",
		as_dict=True,
	)
	for r in rows:
		try:
			text = str(json.loads(r.exif).get("description") or "").strip()
		except ValueError:
			continue
		if len(text) >= 3 and not BOILERPLATE.search(text):
			frappe.db.set_value("Lens Asset", r.name, "description", text[:2000], update_modified=False)
