import ast
from pathlib import Path

import frappe
from frappe.tests import IntegrationTestCase

CLOUDY_APPS = ("cloudy_core", "cloudy_lens", "cloudy_drive")


def _imported_top_level_modules(app: str) -> dict[str, set[str]]:
	"""Map each Python file of an app to the top-level packages it imports."""
	root = Path(frappe.get_app_path(app))
	result = {}
	for path in root.rglob("*.py"):
		tree = ast.parse(path.read_text(), filename=str(path))
		modules = set()
		for node in ast.walk(tree):
			if isinstance(node, ast.Import):
				modules.update(alias.name.split(".")[0] for alias in node.names)
			elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
				modules.add(node.module.split(".")[0])
		result[str(path.relative_to(root))] = modules
	return result


class TestInstallation(IntegrationTestCase):
	def test_all_cloudy_apps_are_installed_after_frappe(self):
		installed = frappe.get_installed_apps()
		for app in CLOUDY_APPS:
			self.assertIn(app, installed)
		self.assertEqual(installed[0], "frappe")
		self.assertLess(installed.index("cloudy_core"), installed.index("cloudy_lens"))
		self.assertLess(installed.index("cloudy_core"), installed.index("cloudy_drive"))

	def test_no_erpnext(self):
		self.assertNotIn("erpnext", frappe.get_installed_apps())

	def test_lens_and_drive_require_core_only(self):
		for app in ("cloudy_lens", "cloudy_drive"):
			self.assertEqual(frappe.get_hooks("required_apps", app_name=app), ["cloudy_core"], app)

	def test_core_does_not_depend_on_lens_or_drive(self):
		for path, modules in _imported_top_level_modules("cloudy_core").items():
			self.assertFalse(modules & {"cloudy_lens", "cloudy_drive"}, path)

	def test_lens_and_drive_are_independent(self):
		for app, other in (("cloudy_lens", "cloudy_drive"), ("cloudy_drive", "cloudy_lens")):
			for path, modules in _imported_top_level_modules(app).items():
				self.assertNotIn(other, modules, f"{app}/{path} imports {other}")

	def test_app_versions_are_declared(self):
		for app in CLOUDY_APPS:
			self.assertTrue(frappe.get_attr(f"{app}.__version__"))

	def test_platform_setup_is_idempotent(self):
		from cloudy_core.install import ensure_platform

		ensure_platform()
		ensure_platform()
		for role in ("Cloudy User", "Cloudy Admin", "Lens User", "Drive User"):
			self.assertEqual(frappe.db.count("Role", {"name": role}), 1)
			self.assertEqual(frappe.db.get_value("Role", role, "desk_access"), 0)

	def test_core_doctypes_are_restricted_to_system_managers(self):
		for doctype in (
			"Cloudy Account",
			"Cloudy Invitation",
			"Cloudy Token",
			"Cloudy Device",
			"Cloudy Audit Event",
			"Cloudy Settings",
		):
			roles = {p.role for p in frappe.get_meta(doctype).permissions}
			self.assertEqual(roles, {"System Manager"}, doctype)
