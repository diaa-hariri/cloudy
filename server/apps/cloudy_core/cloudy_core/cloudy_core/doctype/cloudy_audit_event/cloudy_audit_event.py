import frappe
from frappe import _
from frappe.model.document import Document


class CloudyAuditEvent(Document):
	"""Append-only: events can be inserted and purged by retention, never edited."""

	def validate(self):
		if not self.is_new():
			frappe.throw(_("Audit events cannot be changed"), frappe.PermissionError)

	def on_trash(self):
		if not frappe.flags.cloudy_audit_retention:
			frappe.throw(_("Audit events cannot be deleted"), frappe.PermissionError)
