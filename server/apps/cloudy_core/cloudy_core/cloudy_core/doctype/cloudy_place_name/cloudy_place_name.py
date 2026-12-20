import frappe
from frappe.model.document import Document


class CloudyPlaceName(Document):
	pass


def on_doctype_update():
	frappe.db.add_index("Cloudy Place Name", ["lang", "place_key"])
