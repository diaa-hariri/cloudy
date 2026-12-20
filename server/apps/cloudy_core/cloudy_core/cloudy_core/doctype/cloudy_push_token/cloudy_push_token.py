import frappe
from frappe.model.document import Document


class CloudyPushToken(Document):
	pass


def on_doctype_update():
	frappe.db.add_index("Cloudy Push Token", ["user"])
