"""Lens data and background work around destructive jobs (incident of 2026-12-07, D-109).

- Every scheduled job of the Cloudy apps spares a healthy library, and the trash purge keeps items
  whose trash date is empty.
- An asset made for bytes that were already processed is analysed too: the re-import after the incident
  re-attached stored files whose media processing had finished, so it never reported again and faces,
  smart search and text recognition did not start.
"""

import hashlib
import uuid

import frappe
from cloudy_core.tests import test_storage
from cloudy_core.tests.utils import purge_test_app_data, run_scheduled_jobs

from cloudy_lens import clip, faces, lens, ocr


class TestLensJobs(test_storage.StorageCase):
	def tearDown(self):
		purge_test_app_data()
		super().tearDown()

	def asset(self):
		sha = hashlib.sha256(uuid.uuid4().bytes).hexdigest()
		up = self.ticket(sha=sha, app="lens", content_type="image/jpeg")
		intent, done = self.finish(up["upload_id"], sha=sha)
		blob = intent["blob_id"]
		name = frappe.db.get_value("Lens Asset", {"owner_user": self.user, "blob": blob}, "name")
		if not name:
			name, _ = lens.create_asset(self.user, frappe.get_doc("Cloudy Object Ref", done["ref_id"]))
		return name, blob, done["ref_id"]

	def test_scheduled_jobs_spare_the_library(self):
		kept, _, ref = self.asset()
		undated, _, _ = self.asset()
		frappe.db.set_value("Lens Asset", undated, {"trashed": 1, "trashed_at": None})
		frappe.db.commit()

		run_scheduled_jobs()
		lens.purge_expired_trash()

		for name in (kept, undated):
			self.assertTrue(frappe.db.exists("Lens Asset", name), name)
		self.assertTrue(frappe.db.exists("Cloudy Object Ref", ref))

	def test_asset_of_processed_bytes_is_queued_for_analysis(self):
		_, blob, ref = self.asset()
		values = {"state": "ready", "kind": "image", "variants": "thumb,preview"}
		if frappe.db.exists("Cloudy Media Item", blob):
			frappe.db.set_value("Cloudy Media Item", blob, values, update_modified=False)
		else:
			frappe.get_doc({"doctype": "Cloudy Media Item", "name": blob, **values}).db_insert()
		# The asset is gone (deleted account, emptied trash) while the processed bytes remain.
		frappe.db.delete("Lens Asset", {"owner_user": self.user, "blob": blob})

		asset, duplicate = lens.create_asset(self.user, frappe.get_doc("Cloudy Object Ref", ref))

		self.assertFalse(duplicate)
		row = frappe.db.get_value(
			"Lens Asset", asset, ["media_state", "faces_state", "clip_state", "ocr_state"], as_dict=True
		)
		self.assertEqual(row.media_state, "ready")
		for module, state in ((faces, row.faces_state), (clip, row.clip_state), (ocr, row.ocr_state)):
			if module.settings()["enabled"]:
				self.assertEqual(state, "pending", module.__name__)


class TestLensCounts(TestLensJobs):
	def test_counts_follow_each_page(self):
		ids = [self.asset()[0] for _ in range(5)]
		lens.apply(self.user, ids[:2], "favorite")
		lens.apply(self.user, ids[2:3], "archive")
		lens.apply(self.user, ids[3:4], "trash")
		lens.create_album(self.user, "Summer", ids[:2])
		c = lens.counts(self.user)
		self.assertEqual(
			(c["photos"], c["favorites"], c["archive"], c["trash"], c["albums"]), (3, 2, 1, 1, 1)
		)
		self.assertEqual(lens.counts("nobody@cloudy-test.example")["photos"], 0)  # per account

	def test_utility_cards_show_a_few_of_their_own_items(self):
		values = {"state": "ready", "kind": "image", "variants": "thumb,preview"}
		for i in range(6):
			name, blob, _ = self.asset()
			if frappe.db.exists("Cloudy Media Item", blob):
				frappe.db.set_value("Cloudy Media Item", blob, values, update_modified=False)
			else:
				frappe.get_doc({"doctype": "Cloudy Media Item", "name": blob, **values}).db_insert()
			frappe.db.set_value("Lens Asset", name, {"media_state": "ready", "size": 1000 * (i + 1)})
		samples = lens.utilities(self.user)["samples"]
		self.assertEqual(len(samples["large"]), 4)  # the four largest, never more
		self.assertEqual(len(samples["unlocated"]), 4)  # none of them has a location
		self.assertEqual((samples["duplicate"], samples["similar"], samples["faces"]), ([], [], []))
		other = lens.utilities("nobody@cloudy-test.example")["samples"]
		self.assertTrue(all(v == [] for v in other.values()))  # per account

	def test_admin_overview_counts_what_was_added(self):
		from cloudy_core.api import operations
		from frappe.utils import add_days, getdate

		start, today = add_days(getdate(), -(operations.OVERVIEW_DAYS - 1)), str(getdate())
		before = lens.admin_summary(start)
		self.asset()
		gone = self.asset()[0]
		lens.apply(self.user, [gone], "trash")
		after = lens.admin_summary(start)
		self.assertEqual(after["total"] - before["total"], 1)  # the trash is not kept content
		self.assertEqual(after["week"] - before["week"], 1)
		self.assertEqual(
			after["daily"].get(today, 0) - before["daily"].get(today, 0), 2
		)  # both arrived today

		home = operations.overview(None)
		self.assertEqual([d["date"] for d in home["uploads"]][-1], today)
		self.assertEqual(len(home["uploads"]), operations.OVERVIEW_DAYS)
		self.assertIn("lens", [a["id"] for a in home["apps"]])
		self.assertGreaterEqual(home["uploads"][-1]["count"], 2)

	def test_text_reading_failures_are_bounded_and_listed(self):
		"""A photo that stops the OCR worker is retried a bounded number of times, then failed and listed in
		Administration; a photo whose lease merely ran out is read again; a reported crash is retried."""
		crashed, retried, reported = (self.asset()[0] for _ in range(3))
		past = frappe.utils.add_to_date(frappe.utils.now_datetime(), minutes=-1)
		frappe.db.set_value(
			"Lens Asset",
			crashed,
			{"ocr_state": "processing", "ocr_leased_until": past, "ocr_attempts": ocr.MAX_ATTEMPTS},
		)
		frappe.db.set_value(
			"Lens Asset", retried, {"ocr_state": "processing", "ocr_leased_until": past, "ocr_attempts": 1}
		)

		self.assertEqual(ocr.give_up_abandoned(), 1)
		row = frappe.db.get_value(
			"Lens Asset", crashed, ["ocr_state", "ocr_error", "ocr_leased_until"], as_dict=True
		)
		self.assertEqual(
			(row.ocr_state, row.ocr_error, row.ocr_leased_until), ("failed", ocr.ABANDONED, None)
		)
		self.assertEqual(
			frappe.db.get_value("Lens Asset", retried, "ocr_state"), "processing"
		)  # claimed again by the next worker request
		self.assertIn(crashed, [f["asset"] for f in ocr.admin_overview()["failed"]])

		# The worker reports a crash as retryable: pending again until the last attempt, then failed.
		for attempts, state in ((1, "pending"), (ocr.MAX_ATTEMPTS, "failed")):
			frappe.db.set_value("Lens Asset", reported, {"ocr_state": "processing", "ocr_attempts": attempts})
			error = "the OCR reader stopped while reading (exit -9)"
			answer = ocr.report({"results": [{"asset": reported, "error": error, "permanent": False}]})
			self.assertEqual(answer["accepted"], 0)
			self.assertEqual(
				frappe.db.get_value("Lens Asset", reported, ["ocr_state", "ocr_error"]), (state, error)
			)

		# Administration's retry puts failed photos back in the queue with fresh attempts.
		self.assertGreaterEqual(ocr.retry_failed(), 2)
		self.assertEqual(
			frappe.db.get_value("Lens Asset", crashed, ["ocr_state", "ocr_attempts"]), ("pending", 0)
		)


class TestLensPermanentDeletion(TestLensJobs):
	"""D-150: Lens's trash keeps and counts photos; deleting forever (or the trash's expiry) frees the
	account's storage at once, removes the photo's analysis data and hands the bytes to the collector
	without grace or quarantine."""

	def test_trash_counts_then_delete_forever_frees_at_once(self):
		from cloudy_core.storage import engine

		name, blob, _ = self.asset()
		_, kept, _ = self.asset()
		size = frappe.db.get_value("Cloudy Blob", blob, "size")
		total = engine.usage(self.user)["used_bytes"]
		lens.apply(self.user, [name], "trash")
		frappe.db.commit()
		u = engine.usage(self.user)
		self.assertEqual((u["used_bytes"], u["by_app"]["trash"]["lens"]), (total, size))
		lens.apply(self.user, [name], "restore")
		frappe.db.commit()
		self.assertEqual(engine.usage(self.user)["by_app"]["trash"]["lens"], 0)
		lens.apply(self.user, [name], "trash")
		lens.apply(self.user, [name], "delete")
		frappe.db.commit()
		self.assertEqual(engine.usage(self.user)["used_bytes"], total - size)
		self.assertEqual(frappe.db.get_value("Cloudy Blob", blob, "state"), "releasing")
		self.assertEqual(frappe.db.get_value("Cloudy Blob", kept, "state"), "committed")
		for doctype in ("Lens Face",):
			self.assertFalse(frappe.db.exists(doctype, {"asset": name}))
		# A request sent again (its answer was lost, N-033) succeeds without changing anything more.
		self.assertEqual(lens.apply(self.user, [name], "delete"), 0)
		frappe.db.commit()
		self.assertEqual(engine.usage(self.user)["used_bytes"], total - size)

	def test_empty_trash_in_bounded_requests(self):
		from cloudy_core.storage import engine

		names = [self.asset()[0] for _ in range(5)]
		lens.apply(self.user, names, "trash")
		frappe.db.commit()
		steps = []
		while True:
			deleted, remaining = lens.empty_trash(self.user, limit=2)
			frappe.db.commit()
			steps.append((deleted, remaining))
			if not remaining:
				break
		self.assertEqual(steps, [(2, 3), (2, 1), (1, 0)])
		self.assertFalse(frappe.db.exists("Lens Asset", {"owner_user": self.user, "trashed": 1}))
		self.assertEqual(engine.usage(self.user)["by_app"]["trash"]["lens"], 0)
		self.assertEqual(lens.empty_trash(self.user, limit=2), (0, 0))  # once more: nothing left, no error

	def test_delete_never_reaches_another_accounts_items(self):
		mine, blob, _ = self.asset()
		lens.apply(self.user, [mine], "trash")
		frappe.db.commit()
		# Another account naming this item: nothing happens (and nothing says the item exists).
		self.assertEqual(lens.apply("someone-else@cloudy-test.example", [mine], "delete"), 0)
		frappe.db.commit()
		self.assertTrue(frappe.db.exists("Lens Asset", mine))
		self.assertEqual(frappe.db.get_value("Cloudy Blob", blob, "state"), "committed")
		for action in ("trash", "restore"):
			with self.assertRaises(Exception):
				lens.apply("someone-else@cloudy-test.example", [mine], action)
			frappe.db.rollback()

	def test_expired_trash_is_released_without_another_delay(self):
		from frappe.utils import add_to_date, now_datetime

		name, blob, _ = self.asset()
		lens.apply(self.user, [name], "trash")
		frappe.db.set_value("Lens Asset", name, "trashed_at", add_to_date(now_datetime(), days=-31))
		frappe.db.commit()
		lens.purge_expired_trash()
		self.assertEqual(frappe.db.get_value("Cloudy Blob", blob, "state"), "releasing")
