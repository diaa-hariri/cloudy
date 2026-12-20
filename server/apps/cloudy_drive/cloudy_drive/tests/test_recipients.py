"""The shared recipient picker for Drive (D-193): who it lists, and that a picked account goes through the
existing grant flow, its inheritance and its revocation unchanged."""

import frappe
from cloudy_core.tests import test_storage
from cloudy_core.tests.utils import call, make_user, purge_test_app_data

from cloudy_drive import drive


def _listed(body):
	return [r["email"] for r in body["recipients"]]


class TestDriveRecipients(test_storage.StorageCase):
	def setUp(self):
		super().setUp()
		self.ada = make_user("ada")
		self.lens_only = make_user("lensonly", apps=("lens",))
		self.off = make_user("disabled")
		frappe.db.set_value("User", self.off, "enabled", 0)
		frappe.db.commit()

	def tearDown(self):
		purge_test_app_data()
		super().tearDown()

	def test_lists_eligible_accounts_and_searches(self):
		status, body = call("GET", "drive/recipients", as_user=self.user)
		self.assertEqual(status, 200)
		listed = _listed(body)
		self.assertIn(self.ada, listed)
		# Never the caller, an account without Drive, a disabled account or a system user.
		for absent in (self.user, self.lens_only, self.off, "Administrator", "Guest"):
			self.assertNotIn(absent, listed)
		row = next(r for r in body["recipients"] if r["email"] == self.ada)
		self.assertEqual((row["name"], row["initials"]), ("Test ada", "TA"))
		self.assertTrue(row["id"])

		self.assertEqual(
			_listed(call("GET", "drive/recipients", query={"q": "TEST ADA"}, as_user=self.user)[1]),
			[self.ada],
		)
		by_address = call("GET", "drive/recipients", query={"q": self.ada.split("@")[0]}, as_user=self.user)[
			1
		]
		self.assertEqual(_listed(by_address), [self.ada])
		self.assertEqual(
			_listed(call("GET", "drive/recipients", query={"q": "nobody-zzz"}, as_user=self.user)[1]), []
		)
		# Someone without Drive gets no list at all.
		self.assertEqual(call("GET", "drive/recipients", as_user=self.lens_only)[0], 403)

	def test_picked_account_shares_inherits_and_is_revoked(self):
		root = drive.root_of(self.user).name
		folder = drive.create_folder(self.user, root, "Shared")
		inner = drive.create_folder(self.user, folder.name, "Inside")
		frappe.db.commit()
		picked = next(
			r
			for r in call("GET", "drive/recipients", as_user=self.user)[1]["recipients"]
			if r["email"] == self.ada
		)

		status, body = call(
			"POST",
			f"drive/nodes/{folder.name}/grants",
			{"email": picked["email"], "role": "viewer"},
			as_user=self.user,
		)
		self.assertEqual(status, 200)
		grant = next(g for g in body["grants"] if g["email"] == self.ada)
		self.assertEqual(grant["role"], "viewer")
		# Inherited: the folder's content is readable, not changeable.
		self.assertEqual(call("GET", f"drive/nodes/{inner.name}", as_user=self.ada)[0], 200)
		self.assertNotEqual(
			call("PATCH", f"drive/nodes/{inner.name}", {"name": "Renamed"}, as_user=self.ada)[0], 200
		)
		# The role changes in place; the picker never adds a second grant.
		body = call(
			"POST",
			f"drive/nodes/{folder.name}/grants",
			{"email": self.ada, "role": "editor"},
			as_user=self.user,
		)[1]
		self.assertEqual([g["role"] for g in body["grants"] if g["email"] == self.ada], ["editor"])
		# Revocation takes effect at the next request.
		call("DELETE", f"drive/nodes/{folder.name}/grants/{grant['id']}", as_user=self.user)
		self.assertEqual(call("GET", f"drive/nodes/{inner.name}", as_user=self.ada)[0], 404)
		# A recipient the picker would not offer is refused by the grant flow too.
		status, body = call(
			"POST",
			f"drive/nodes/{folder.name}/grants",
			{"email": self.lens_only, "role": "viewer"},
			as_user=self.user,
		)
		self.assertEqual((status, body["code"]), (404, "recipient_not_found"))
