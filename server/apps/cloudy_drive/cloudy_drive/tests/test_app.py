import frappe
from cloudy_core.api.router import Route
from frappe.tests import IntegrationTestCase


class TestApp(IntegrationTestCase):
	def test_installed_with_core(self):
		installed = frappe.get_installed_apps()
		self.assertIn("cloudy_drive", installed)
		self.assertIn("cloudy_core", installed)

	def test_registered_routes_are_valid(self):
		for dotted in frappe.get_hooks("cloudy_api_routes", app_name="cloudy_drive"):
			for route in frappe.get_attr(dotted):
				self.assertIsInstance(route, Route)
