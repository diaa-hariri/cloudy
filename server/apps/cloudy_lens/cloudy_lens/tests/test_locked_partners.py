"""Locked folder and partner sharing (design 34 to 36, D-121): what each one shows, to whom, and when."""

import frappe
from cloudy_core import ratelimit
from cloudy_core.api.router import ApiError
from cloudy_core.tests.utils import PASSWORD, call, make_user

from cloudy_lens import lens
from cloudy_lens.tests.test_lens_jobs import TestLensJobs


def _ids(user, view="timeline", subject=None):
	return {
		a.name
		for b in lens.buckets(view, user, subject)
		for a in lens.month_assets(view, user, b["month"], subject)
	}


class TestLockedFolder(TestLensJobs):
	def setUp(self):
		super().setUp()
		ratelimit.reset_all()
		frappe.set_user(self.user)

	def tearDown(self):
		frappe.set_user("Administrator")
		super().tearDown()

	def test_locked_items_leave_every_listing_until_unlocked(self):
		kept, hidden = self.asset()[0], self.asset()[0]
		album = lens.create_album(self.user, "Trip", [kept, hidden])
		lens.apply(self.user, [hidden], "favorite")
		frappe.db.commit()  # earlier requests: an error answer below rolls back its own request only

		status, body = call("POST", "lens/locked/move", {"ids": [hidden], "locked": True})
		self.assertEqual((status, body["code"]), (409, "locked_folder_not_set_up"))
		status, body = call("PUT", "lens/locked/pin", {"pin": "2468", "password": "wrong"})
		self.assertEqual((status, body["code"]), (403, "password_incorrect"))
		status, body = call("PUT", "lens/locked/pin", {"pin": "2468", "password": PASSWORD})
		self.assertEqual(status, 200)
		self.assertEqual((body["configured"], body["pin_length"], body["unlocked"]), (True, 4, True))
		self.assertEqual(
			call("POST", "lens/locked/move", {"ids": [hidden], "locked": True})[1], {"changed": 1}
		)

		for view, subject in (("timeline", None), ("favorites", None), ("album", album)):
			self.assertEqual(_ids(self.user, view, subject), {kept} if view != "favorites" else set(), view)
		self.assertEqual(lens.counts(self.user)["photos"], 1)
		self.assertEqual(_ids(self.user, "locked"), {hidden})

		call("POST", "lens/locked/lock")
		status, body = call("GET", "lens/timeline", query={"view": "locked"})
		self.assertEqual((status, body["code"]), (403, "locked_folder_locked"))
		with self.assertRaises(ApiError):  # the scope fails closed without the API's check
			_ids(self.user, "locked")
		self.assertEqual(call("GET", f"lens/assets/{hidden}")[0], 404)
		self.assertEqual(call("PATCH", f"lens/assets/{hidden}", {"favorite": False})[0], 404)
		ref = frappe.db.get_value("Lens Asset", hidden, "ref")
		self.assertFalse(lens.ref_readable(ref, self.user))
		self.assertEqual(call("GET", "lens/locked")[1]["count"], None)

		status, body = call("POST", "lens/locked/unlock", {"pin": "1111"})
		self.assertEqual((status, body["code"], body["attempts_left"]), (403, "pin_incorrect", 4))
		self.assertEqual(call("POST", "lens/locked/unlock", {"pin": "2468"})[1]["count"], 1)
		self.assertEqual(call("GET", f"lens/assets/{hidden}")[0], 200)
		status, body = call("POST", "lens/assets/bulk", {"ids": [hidden], "action": "trash"})
		self.assertEqual((status, body["code"]), (409, "locked_folder_item"))
		self.assertTrue(lens.ref_readable(ref, self.user))

		self.assertEqual(
			call("POST", "lens/locked/move", {"ids": [hidden], "locked": False})[1], {"changed": 1}
		)
		self.assertEqual(_ids(self.user, "album", album), {kept, hidden})

	def test_wrong_pins_are_limited_and_a_new_pin_ends_unlocks(self):
		call("PUT", "lens/locked/pin", {"pin": "135790", "password": PASSWORD})
		call("POST", "lens/locked/lock")
		for _ in range(5):
			self.assertEqual(call("POST", "lens/locked/unlock", {"pin": "000000"})[0], 403)
		status, body = call("POST", "lens/locked/unlock", {"pin": "135790"})
		self.assertEqual((status, body["code"]), (429, "rate_limited"))

		ratelimit.reset_all()
		self.assertTrue(call("POST", "lens/locked/unlock", {"pin": "135790"})[1]["unlocked"])
		# Another session of the same account changes the PIN: this session's unlock ends.
		frappe.db.set_value("Lens Locked Folder", self.user, "pin_epoch", 99)
		self.assertFalse(call("GET", "lens/locked")[1]["unlocked"])

	def test_locked_items_are_deleted_without_the_trash(self):
		item = self.asset()[0]
		call("PUT", "lens/locked/pin", {"pin": "2468", "password": PASSWORD})
		call("POST", "lens/locked/move", {"ids": [item], "locked": True})
		self.assertEqual(call("POST", "lens/locked/delete", {"ids": [item]})[1], {"deleted": 1})
		self.assertFalse(frappe.db.exists("Lens Asset", item))
		self.assertEqual(lens.counts(self.user)["trash"], 0)

	def test_moving_in_revokes_links_to_the_item(self):
		from cloudy_core import links

		item = self.asset()[0]
		frappe.db.set_single_value("Cloudy Settings", "share_links_enabled", 1)
		link = links.create(self.user, "lens_asset", item)
		call("PUT", "lens/locked/pin", {"pin": "2468", "password": PASSWORD})
		call("POST", "lens/locked/move", {"ids": [item], "locked": True})
		self.assertTrue(frappe.db.get_value("Cloudy Share Link", link["id"], "revoked_at"))

	def test_album_links_never_cover_locked_items(self):
		"""CLD-05: an album link created before a photo is locked stops covering it everywhere."""
		from cloudy_core import links as core_links

		from cloudy_lens import links as lens_links

		kept, _, kept_ref = self.asset()
		secret, _, secret_ref = self.asset()
		album = lens.create_album(self.user, "Shared", [kept, secret])
		frappe.db.set_single_value("Cloudy Settings", "share_links_enabled", 1)
		link = core_links.create(self.user, "lens_album", album)
		row = frappe.get_doc("Cloudy Share Link", link["id"])
		self.assertTrue(core_links.covers(row.name, secret_ref, self.user))
		self.assertEqual(len(lens_links.archive_entries(row, {})[1]), 2)

		call("PUT", "lens/locked/pin", {"pin": "2468", "password": PASSWORD})
		call("POST", "lens/locked/move", {"ids": [secret], "locked": True})
		self.assertFalse(frappe.db.get_value("Cloudy Share Link", link["id"], "revoked_at"))
		self.assertFalse(core_links.covers(row.name, secret_ref, self.user))
		self.assertTrue(core_links.covers(row.name, kept_ref, self.user))
		self.assertEqual([r for r, _ in lens_links.archive_entries(row, {})[1]], [kept_ref])
		with self.assertRaises(ApiError) as e:
			lens_links.download_ref(row, secret)
		self.assertEqual(e.exception.status, 404)
		self.assertEqual(lens_links.download_ref(row, kept)[0].name, kept_ref)
		self.assertEqual(lens_links.content(row, {})["total"], 1)
		self.assertEqual([r for r, _ in lens.archive_entries(self.user, [], album)[1]], [kept_ref])

		call("POST", "lens/locked/move", {"ids": [secret], "locked": False})
		self.assertTrue(core_links.covers(row.name, secret_ref, self.user))
		self.assertEqual(len(lens_links.archive_entries(row, {})[1]), 2)


class TestPartners(TestLensJobs):
	def setUp(self):
		super().setUp()
		self.partner = make_user("partner")
		self.stranger = make_user("stranger")

	def test_a_partner_sees_the_timeline_only(self):
		shown, archived, locked_item = self.asset()[0], self.asset()[0], self.asset()[0]
		lens.apply(self.user, [archived], "archive")
		frappe.db.commit()
		frappe.set_user(self.user)
		call("PUT", "lens/locked/pin", {"pin": "2468", "password": PASSWORD})
		call("POST", "lens/locked/move", {"ids": [locked_item], "locked": True})

		status, body = call("POST", "lens/partners", {"email": self.user})
		self.assertEqual((status, body["code"]), (409, "share_self"))
		status, body = call("POST", "lens/partners", {"email": self.partner})
		self.assertEqual(status, 200)
		pid = body["shared_by_me"][0]["id"]
		frappe.set_user("Administrator")

		status, body = call("GET", "lens/partners", as_user=self.partner)
		self.assertEqual([p["email"] for p in body["shared_with_me"]], [self.user])
		self.assertTrue(
			frappe.db.exists("Cloudy Notification", {"user": self.partner, "kind": "lens.partner.shared"})
		)
		status, body = call(
			"GET", "lens/timeline", query={"view": "partner", "album": pid}, as_user=self.partner
		)
		self.assertEqual(sum(b["count"] for b in body["buckets"]), 1)
		self.assertEqual(_ids(self.partner, "partner", pid), {shown})
		# The scope itself resolves the partnership: an owner's address or another account's partnership
		# opens nothing.
		with self.assertRaises(ApiError):
			_ids(self.stranger, "partner", self.user)
		with self.assertRaises(ApiError):
			_ids(self.stranger, "partner", pid)
		self.assertEqual(call("GET", f"lens/assets/{shown}", as_user=self.partner)[0], 200)
		for other in (archived, locked_item):
			self.assertEqual(call("GET", f"lens/assets/{other}", as_user=self.partner)[0], 404)
		# Read-only: a partner cannot change the owner's photos.
		self.assertEqual(
			call("PATCH", f"lens/assets/{shown}", {"favorite": True}, as_user=self.partner)[0], 404
		)
		# Someone else cannot open the partnership.
		status, _ = call(
			"GET", "lens/timeline", query={"view": "partner", "album": pid}, as_user=self.stranger
		)
		self.assertEqual(status, 404)
		self.assertEqual(call("GET", f"lens/assets/{shown}", as_user=self.stranger)[0], 404)

		# The partner stops seeing it.
		self.assertEqual(call("DELETE", f"lens/partners/{pid}", as_user=self.partner)[0], 200)
		self.assertEqual(call("GET", f"lens/assets/{shown}", as_user=self.partner)[0], 404)


class TestLensLinks(TestLensJobs):
	def test_lens_links_list_with_their_subject(self):
		from cloudy_core import links

		frappe.db.set_single_value("Cloudy Settings", "share_links_enabled", 1)
		item = self.asset()[0]
		album = lens.create_album(self.user, "Coast", [item])
		links.create(self.user, "lens_asset", item)
		gone = links.create(self.user, "lens_album", album)
		links.revoke(self.user, gone["id"])
		frappe.db.commit()
		status, body = call("GET", "lens/links", as_user=self.user)
		self.assertEqual(status, 200)
		self.assertEqual([(r["target_type"], r["target_id"]) for r in body["links"]], [("lens_asset", item)])
		self.assertIn("thumb", body["links"][0])
