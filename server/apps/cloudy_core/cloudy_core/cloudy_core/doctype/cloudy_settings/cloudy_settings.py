import posixpath

import frappe
from frappe import _
from frappe.model.document import Document

# (field, minimum, maximum) for every numeric setting.
LIMITS = (
	("invitation_ttl_hours", 1, 24 * 30),
	("verification_ttl_hours", 1, 24 * 7),
	("recovery_ttl_minutes", 5, 24 * 60),
	("session_idle_hours", 1, 24 * 90),
	("session_max_age_days", 1, 365),
	("login_max_failures", 3, 50),
	("login_lockout_minutes", 1, 24 * 60),
	("min_password_length", 8, 128),
	("min_password_score", 0, 4),
	("audit_retention_days", 30, 3650),
	("storage_default_quota_gb", 0, 1_000_000),
	("max_upload_size_gb", 1, 10_000),
	("max_parallel_uploads", 1, 64),
	("upload_ticket_minutes", 1, 15),
	("upload_idle_hours", 1, 24 * 30),
	("download_ttl_minutes", 1, 24 * 60),
	("media_download_hours", 1, 24),
	("gc_grace_hours", 1, 24 * 30),
	("quarantine_retention_days", 1, 365),
)


class CloudySettings(Document):
	def validate(self):
		self.server_name = (self.server_name or "").strip()
		if not self.server_name:
			frappe.throw(_("Server name is required"))
		for fieldname, low, high in LIMITS:
			value = self.get(fieldname)
			if value is None or not low <= int(value) <= high:
				frappe.throw(_("{0} must be between {1} and {2}").format(fieldname, low, high))
		self.storage_root = normalise_storage_root(self.storage_root)

	def on_update(self):
		from cloudy_core import audit
		from cloudy_core.install import sync_frappe_settings

		sync_frappe_settings(self)
		before = self.get_doc_before_save()
		changed = sorted(
			df.fieldname
			for df in self.meta.fields
			if df.fieldtype not in ("Section Break", "Column Break")
			and (before is None or before.get(df.fieldname) != self.get(df.fieldname))
		)
		if changed and not (frappe.flags.in_install or frappe.flags.cloudy_installing):
			audit.record("admin.settings_changed", fields=changed)
			audit.flush()


def normalise_storage_root(value: str | None) -> str | None:
	"""Validate the informational storage root. Core never touches the storage filesystem."""
	value = (value or "").strip()
	if not value:
		return None
	if not value.startswith("/") or "\0" in value or len(value) > 255:
		frappe.throw(_("Storage root must be an absolute path"))
	parts = value.split("/")
	if ".." in parts or "." in parts:
		frappe.throw(_("Storage root must not contain '.' or '..'"))
	normalised = posixpath.normpath(value)
	if normalised in ("/", "/mnt", "/srv", "/home", "/var", "/tmp"):
		frappe.throw(_("Storage root must be a dedicated directory, not {0}").format(normalised))
	return normalised
