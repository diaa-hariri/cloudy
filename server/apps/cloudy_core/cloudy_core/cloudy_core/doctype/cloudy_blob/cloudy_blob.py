import frappe
from frappe.model.document import Document


class CloudyBlob(Document):
	pass


def on_doctype_update():
	# Relocation work (storage/relocate.py) is found through these: few rows ever have a value.
	frappe.db.add_index("Cloudy Blob", ["storage_target"], "storage_target_index")
	frappe.db.add_index("Cloudy Blob", ["storage_prev"], "storage_prev_index")
