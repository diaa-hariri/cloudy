"""Face models changed to YuNet + SFace (D-163): embeddings of another model are not comparable.

Libraries with faces from the earlier model lose those embeddings (boxes, people, names and corrections stay)
and are scanned again; the scan matches each new detection to the earlier face at the same place (IoU > 0.5),
so it keeps its person. Score and distance settings measured for the earlier model return to the defaults.
"""

import json

import frappe


def execute():
	from cloudy_lens import faces

	raw = frappe.db.get_global(faces.SETTINGS_KEY)
	if raw:
		stored = json.loads(raw)
		for key in ("min_score", "max_distance", "duplicate_distance"):
			stored.pop(key, None)
		frappe.db.set_global(faces.SETTINGS_KEY, json.dumps(stored))
	users = frappe.db.sql_list(
		"""select distinct owner_user from `tabLens Face`
		where ifnull(model, '') not in (%s, 'manual')""",
		faces.MODEL,
	)
	for user in users:
		frappe.db.sql("update `tabLens Face` set embedding = '' where owner_user = %s", user)
		faces.queue(user=user, missing_only=False)
