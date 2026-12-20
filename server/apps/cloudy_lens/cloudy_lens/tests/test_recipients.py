"""The shared recipient picker for Lens (D-193): album sharing never opens the private library, and Partner
Sharing stays one-way, both reached through the accounts the picker lists."""

import frappe
from cloudy_core.tests.utils import call, make_user

from cloudy_lens import lens
from cloudy_lens.tests.test_lens_jobs import TestLensJobs


def _listed(body):
	return [r["email"] for r in body["recipients"]]


class TestLensRecipients(TestLensJobs):
	def setUp(self):
		super().setUp()
		self.ada = make_user("ada")
		self.drive_only = make_user("driveonly", apps=("drive",))
		frappe.db.commit()

	def test_lists_lens_accounts_only(self):
		listed = _listed(call("GET", "lens/recipients", as_user=self.user)[1])
		self.assertIn(self.ada, listed)
		for absent in (self.user, self.drive_only):
			self.assertNotIn(absent, listed)
		self.assertEqual(
			_listed(call("GET", "lens/recipients", query={"q": "ada"}, as_user=self.user)[1]), [self.ada]
		)
		self.assertEqual(call("GET", "lens/recipients", as_user=self.drive_only)[0], 403)

	def test_album_share_opens_the_album_only_and_is_revoked(self):
		inside, outside = self.asset()[0], self.asset()[0]
		album = lens.create_album(self.user, "Trip", [inside])
		frappe.db.commit()
		picked = _listed(call("GET", "lens/recipients", query={"q": "ada"}, as_user=self.user)[1])[0]

		status, body = call(
			"POST", f"lens/albums/{album}/shares", {"email": picked, "role": "viewer"}, as_user=self.user
		)
		self.assertEqual(status, 200)
		self.assertEqual([(s["email"], s["role"]) for s in body["shares"]], [(self.ada, "viewer")])
		self.assertEqual(call("GET", f"lens/assets/{inside}", as_user=self.ada)[0], 200)
		# The rest of the owner's library stays private, and no partnership appears.
		self.assertEqual(call("GET", f"lens/assets/{outside}", as_user=self.ada)[0], 404)
		self.assertEqual(call("GET", "lens/partners", as_user=self.ada)[1]["shared_with_me"], [])

		call("POST", f"lens/albums/{album}/shares/remove", {"email": self.ada}, as_user=self.user)
		self.assertEqual(call("GET", f"lens/albums/{album}", as_user=self.ada)[0], 404)
		self.assertEqual(call("GET", f"lens/assets/{inside}", as_user=self.ada)[0], 404)

	def test_partner_sharing_is_one_way(self):
		mine = self.asset()[0]
		frappe.db.commit()
		picked = _listed(call("GET", "lens/recipients", query={"q": "ada"}, as_user=self.user)[1])[0]

		body = call("POST", "lens/partners", {"email": picked}, as_user=self.user)[1]
		self.assertEqual([p["email"] for p in body["shared_by_me"]], [self.ada])
		self.assertEqual(body["shared_with_me"], [])
		seen = call("GET", "lens/partners", as_user=self.ada)[1]
		self.assertEqual([p["email"] for p in seen["shared_with_me"]], [self.user])
		self.assertEqual(seen["shared_by_me"], [])  # nothing reciprocal
		self.assertEqual(call("GET", f"lens/assets/{mine}", as_user=self.ada)[0], 200)

		call("DELETE", f"lens/partners/{body['shared_by_me'][0]['id']}", as_user=self.user)
		self.assertEqual(call("GET", f"lens/assets/{mine}", as_user=self.ada)[0], 404)
