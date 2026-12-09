import frappe
from frappe.tests import IntegrationTestCase

from cloudy_core import storage
from cloudy_core.cloudy_core.doctype.cloudy_settings.cloudy_settings import normalise_storage_root
from cloudy_core.settings import admin_view


class TestSettings(IntegrationTestCase):
	def tearDown(self):
		frappe.db.rollback()

	def test_every_setting_is_stored(self):
		stored = frappe.db.get_singles_dict("Cloudy Settings", cast=False)
		for df in frappe.get_meta("Cloudy Settings").fields:
			if df.default is not None:
				self.assertNotIn(stored.get(df.fieldname), (None, ""), df.fieldname)

	def test_limits_are_validated(self):
		for field, value in (
			("session_idle_hours", 0),
			("min_password_score", 5),
			("login_max_failures", 1),
			("audit_retention_days", 1),
		):
			doc = frappe.get_doc("Cloudy Settings")
			doc.set(field, value)
			with self.subTest(field=field), self.assertRaises(frappe.ValidationError):
				doc.save(ignore_permissions=True)

	def test_storage_root_is_validated_strictly(self):
		self.assertEqual(normalise_storage_root(" /mnt/storage/cloudy/ "), "/mnt/storage/cloudy")
		self.assertIsNone(normalise_storage_root(""))
		for bad in ("relative/path", "/", "/mnt", "/srv", "/mnt/storage/../etc", "/a/./b", "/x\0y"):
			with self.subTest(bad=bad), self.assertRaises(frappe.ValidationError):
				normalise_storage_root(bad)

	def test_storage_is_ready_only_after_a_fresh_volume_report(self):
		frappe.db.delete("Cloudy Storage Volume", storage.VOLUME)
		self.assertEqual(
			storage.status(),
			{"configured": True, "ready": False, "writable": False, "reason": "storage_not_reported"},
		)
		self.assertFalse(admin_view()["storage"]["ready"])

	def test_frappe_session_expiry_follows_cloudy_settings(self):
		doc = frappe.get_doc("Cloudy Settings")
		doc.session_idle_hours = 12
		doc.save(ignore_permissions=True)
		self.assertEqual(frappe.db.get_single_value("System Settings", "session_expiry"), "12:00:00")
		self.assertTrue(frappe.db.exists("Cloudy Audit Event", {"event": "admin.settings_changed"}))
