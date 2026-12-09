"""Queue PDF renditions for office documents stored before the office worker existed."""

import frappe

from cloudy_core.storage import media


def execute():
	rows = frappe.db.sql(
		"""select b.name, b.object_key, r.content_type from `tabCloudy Blob` b
		join `tabCloudy Object Ref` r on r.`blob` = b.name
		where b.state = 'committed' and r.content_type in %s group by b.name""",
		(tuple(media.DOCUMENT_TYPES),),
		as_dict=True,
	)
	for r in rows:
		media.ensure_item(r.name, r.object_key, r.content_type)
