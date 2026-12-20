import frappe
from frappe.tests import IntegrationTestCase

from cloudy_core.devguard import NotDisposable, require_disposable


class TestDestructiveToolingFailsClosed(IntegrationTestCase):
	def setUp(self):
		self.saved = {k: frappe.conf.get(k) for k in ("cloudy_environment", "cloudy_protected")}
		self.site = frappe.local.site

	def tearDown(self):
		for k, v in self.saved.items():
			if v is None:
				frappe.conf.pop(k, None)
			else:
				frappe.conf[k] = v
		frappe.local.site = self.site

	def test_only_positively_identified_development_sites_are_disposable(self):
		frappe.conf.cloudy_environment = "test"
		require_disposable("test")  # this test site
		for env in ("production", "demo", "", None):
			frappe.conf.cloudy_environment = env
			with self.assertRaises(NotDisposable):
				require_disposable("delete")
		frappe.conf.cloudy_environment = "development"
		frappe.local.site = "cloud.example.com"  # a real host name: a server or the public demo
		with self.assertRaises(NotDisposable):
			require_disposable("delete")
		frappe.local.site = self.site
		frappe.conf.cloudy_protected = 1
		with self.assertRaises(NotDisposable):
			require_disposable("delete")
