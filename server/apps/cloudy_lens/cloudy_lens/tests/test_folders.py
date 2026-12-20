"""Folders (owner's amendment of 2026-12-12): the library by year, month and day of capture."""

import frappe
from cloudy_core import ratelimit
from cloudy_core.tests.utils import call, make_user

from cloudy_lens import lens
from cloudy_lens.tests.test_lens_jobs import TestLensJobs


class TestFolders(TestLensJobs):
	def setUp(self):
		super().setUp()
		ratelimit.reset_all()
		frappe.set_user(self.user)

	def tearDown(self):
		frappe.set_user("Administrator")
		super().tearDown()

	def dated(self, when):
		name = self.asset()[0]
		frappe.db.set_value("Lens Asset", name, "taken_at", when)
		return name

	def test_years_months_days_and_a_paged_day(self):
		a = self.dated("2024-03-05 10:00:00")
		b = self.dated("2024-03-05 18:00:00")
		c = self.dated("2024-03-07 09:00:00")
		d = self.dated("2025-01-01 00:00:00")
		archived, trashed = self.dated("2024-03-05 12:00:00"), self.dated("2024-03-05 13:00:00")
		lens.apply(self.user, [archived], "archive")
		lens.apply(self.user, [trashed], "trash")
		frappe.db.commit()

		status, body = call("GET", "lens/folders")
		self.assertEqual(status, 200)
		self.assertEqual([(f["folder"], f["count"]) for f in body["folders"]], [("2025", 1), ("2024", 3)])
		self.assertEqual(body["folders"][0]["cover"]["id"], d)
		oldest = call("GET", "lens/folders", query={"order": "asc"})[1]
		self.assertEqual([f["folder"] for f in oldest["folders"]], ["2024", "2025"])
		self.assertEqual(oldest["folders"][0]["cover"]["id"], a, "oldest first: the first item is the cover")

		months = call("GET", "lens/folders/2024")[1]["folders"]
		self.assertEqual([(f["folder"], f["count"]) for f in months], [("2024-03", 3)])
		days = call("GET", "lens/folders/2024/03")[1]["folders"]
		self.assertEqual(
			[(f["folder"], f["count"], f["cover"]["id"]) for f in days],
			[("2024-03-07", 1, c), ("2024-03-05", 2, b)],
		)

		first = call("GET", "lens/folders/2024/03/05", query={"limit": "1"})[1]
		self.assertEqual(([i["id"] for i in first["items"]], first["next"]), ([b], b))
		second = call("GET", "lens/folders/2024/03/05", query={"limit": "1", "after": b})[1]
		self.assertEqual(([i["id"] for i in second["items"]], second["next"]), ([a], None))
		asc = call("GET", "lens/folders/2024/03/05", query={"order": "asc"})[1]
		self.assertEqual([i["id"] for i in asc["items"]], [a, b])

		# The day is also a Library scope (the web grid, viewer and actions).
		self.assertEqual(
			{x.name for x in lens.month_assets("day", self.user, "2024-03", "2024-03-05")}, {a, b}
		)
		self.assertEqual(
			call("GET", "lens/timeline", query={"view": "day", "day": "2024-03-05"})[1]["buckets"],
			[{"month": "2024-03", "count": 2}],
		)

		for path in ("lens/folders/24", "lens/folders/2024/13", "lens/folders/2024/03/32"):
			self.assertEqual(call("GET", path)[0], 404, path)
		self.assertEqual(call("GET", "lens/folders/2024/02/30")[0], 400)
		body = str(call("GET", "lens/folders/2024/03/05")[1])
		self.assertNotIn("/library/", body, "no storage path is ever exposed")
		self.assertNotIn("objects/", body)

	def test_only_the_callers_own_visible_items(self):
		mine = self.dated("2024-06-01 10:00:00")
		other = make_user("folders-other")
		frappe.db.set_value("Lens Asset", mine, "hidden", 1)  # e.g. a Live Photo's video
		frappe.db.commit()
		self.assertEqual(call("GET", "lens/folders")[1]["folders"], [])
		frappe.db.set_value("Lens Asset", mine, "hidden", 0)
		frappe.db.commit()
		self.assertEqual(call("GET", "lens/folders", as_user=other)[1]["folders"], [])
		self.assertEqual(call("GET", "lens/folders/2024/06/01", as_user=other)[1]["items"], [])
		frappe.db.set_value("Lens Asset", mine, "locked", 1)
		frappe.db.commit()
		self.assertEqual(call("GET", "lens/folders")[1]["folders"], [], "the locked folder stays out")
		frappe.set_user("Guest")
		self.assertEqual(call("GET", "lens/folders")[0], 401)
