"""Storage usage: what the account stores, split per app, isolated per account, and repaired when it
drifts (incident of 2026-12-07: recreated accounts showed 0 B while their files were stored)."""

import hashlib
import uuid

import frappe

from cloudy_core import audit
from cloudy_core.identity import accounts
from cloudy_core.storage import engine
from cloudy_core.tests import test_storage
from cloudy_core.tests.utils import call, make_user


def split(u: dict) -> dict:
	return {k: u["by_app"][k] for k in ("lens", "drive", "other")}


class TestUsage(test_storage.StorageCase):
	def stored(self, user=None, app="drive", size=1000):
		sha = hashlib.sha256(uuid.uuid4().bytes).hexdigest()
		up = self.ticket(user=user, size=size, sha=sha, app=app)
		intent, done = self.finish(up["upload_id"], size=size, sha=sha)
		return intent["blob_id"], done["ref_id"]

	def test_usage_counts_stored_bytes_per_app_without_quota(self):
		self.stored(app="drive", size=1000)
		self.stored(app="lens", size=3000)
		u = engine.usage(self.user)
		self.assertEqual(u["used_bytes"], 4000)
		self.assertEqual(split(u), {"lens": 3000, "drive": 1000, "other": 0})
		self.assertIsNone(u["quota_bytes"])  # no quota: still the real usage

	def test_a_file_in_both_apps_counts_once(self):
		_, ref = self.stored(app="drive", size=2000)
		engine.copy_ref(self.user, ref, "lens")
		u = engine.usage(self.user)
		self.assertEqual(u["used_bytes"], 2000)
		self.assertEqual(split(u), {"lens": 2000, "drive": 0, "other": 0})

	def test_unreferenced_bytes_count_until_collected(self):
		_, ref = self.stored(size=1500)
		engine.delete_ref(self.user, ref)
		u = engine.usage(self.user)
		self.assertEqual(u["used_bytes"], 1500)
		self.assertEqual(u["by_app"]["other"], 1500)
		# Shown as awaiting cleanup, with the time garbage collection may free it.
		self.assertEqual((u["cleanup"]["bytes"], u["cleanup"]["files"]), (1500, 1))
		self.assertTrue(u["cleanup"]["freed_by"])
		self.assertEqual(
			engine.usage(make_user("tidy"))["cleanup"],
			{
				"bytes": 0,
				"files": 0,
				"freed_by": None,
				"releasing_bytes": 0,
				"releasing_files": 0,
				"failed_files": 0,
				"error": None,
			},
		)

	def test_other_accounts_files_are_not_counted(self):
		other = make_user("neighbour")
		self.stored(user=other, size=7000)
		self.stored(size=1000)
		self.assertEqual(engine.usage(self.user)["used_bytes"], 1000)
		self.assertEqual(engine.usage(other)["used_bytes"], 7000)
		self.assertEqual(engine.usage(self.user)["by_app"]["drive"], 1000)

	def test_recount_repairs_drift_and_is_audited(self):
		self.stored(size=1200)
		frappe.db.set_value("Cloudy Account", {"user": self.user}, "used_bytes", 0)
		result = engine.recount_usage(self.user, reason="test")
		self.assertEqual((result["before"], result["after"]), (0, 1200))
		self.assertEqual(engine.usage(self.user)["used_bytes"], 1200)
		audit.flush()
		frappe.db.commit()
		self.assertTrue(
			frappe.db.exists(
				"Cloudy Audit Event", {"event": "storage.usage_reconciled", "subject": self.user}
			)
		)
		self.assertEqual(engine.recount_usage(self.user)["before"], 1200)  # nothing to repair now

	def test_recreated_account_starts_from_its_stored_files(self):
		blob, ref = self.stored(size=2500)
		engine.delete_ref(self.user, ref)  # what the account purge does to every reference
		frappe.db.delete("Cloudy Account", {"user": self.user})
		frappe.delete_doc("User", self.user, ignore_permissions=True, force=True, delete_permanently=True)
		frappe.db.commit()
		accounts.provision(
			self.user,
			"Test again",
			password=None,
			apps={"lens": True, "drive": True},
			admin=False,
			created_via="admin",
			email_verified=True,
		)
		frappe.db.commit()
		self.assertEqual(engine.usage(self.user)["used_bytes"], 2500)
		# Deduplication references the surviving file again: still counted once.
		sha = frappe.db.get_value("Cloudy Blob", blob, "sha256")
		again = self.ticket(size=2500, sha=sha)
		self.assertTrue(again["deduplicated"])
		self.assertEqual(engine.usage(self.user)["used_bytes"], 2500)
		self.assertEqual(engine.usage(self.user)["by_app"]["drive"], 2500)

	def test_adopt_blob_only_takes_own_unreferenced_files(self):
		blob, ref = self.stored(size=900)
		with self.assertRaises(Exception):
			engine.adopt_blob(self.user, blob, "drive", "x.bin", None)  # still referenced
		engine.delete_ref(self.user, ref)
		other = make_user("stranger")
		with self.assertRaises(Exception):
			engine.adopt_blob(other, blob, "drive", "x.bin", None)
		self.assertEqual([b.name for b in engine.unreferenced_blobs(self.user)], [blob])
		adopted = engine.adopt_blob(self.user, blob, "drive", "x.bin", None)
		self.assertEqual(adopted.blob, blob)
		self.assertEqual(frappe.db.get_value("Cloudy Blob", blob, "state"), "committed")
		self.assertEqual(engine.unreferenced_blobs(self.user), [])


class TestPermanentDeletion(TestUsage):
	"""D-150: a confirmed permanent deletion releases the account's storage in its transaction and the
	collector deletes the bytes at its next pass: no grace period, no quarantine."""

	def release(self, ref, user=None):
		engine.drop_ref(user or self.user, ref, release=True)
		frappe.db.commit()

	def test_release_frees_usage_at_once_and_deletes_without_quarantine(self):
		self.stored(size=4000)
		blob, ref = self.stored(size=1500)
		self.release(ref)
		u = engine.usage(self.user)
		self.assertEqual(u["used_bytes"], 4000)
		self.assertEqual(split(u)["other"], 0)
		self.assertEqual((u["cleanup"]["releasing_bytes"], u["cleanup"]["releasing_files"]), (1500, 1))
		self.assertEqual(u["cleanup"]["bytes"], 0)  # nothing waits for a grace period
		self.assertEqual(engine.recount_usage(self.user)["after"], 4000)  # the recount agrees
		claim = engine.gc_claim(50)
		self.assertIn(blob, [c["blob_id"] for c in claim["delete"]])
		self.assertNotIn(blob, [c["blob_id"] for c in claim["quarantine"]])
		engine.gc_done([], [], [], [blob], [])
		self.assertEqual(frappe.db.get_value("Cloudy Blob", blob, "state"), "deleted")
		self.assertFalse(frappe.db.exists("Cloudy Media Item", blob))
		self.assertEqual(engine.usage(self.user)["cleanup"]["releasing_files"], 0)
		self.assertEqual(engine.usage(self.user)["used_bytes"], 4000)

	def test_a_file_still_used_elsewhere_is_kept(self):
		blob, ref = self.stored(size=2000)
		copy = engine.copy_ref(self.user, ref, "lens")
		self.release(ref)
		self.assertEqual(frappe.db.get_value("Cloudy Blob", blob, "state"), "committed")
		self.assertEqual(engine.usage(self.user)["used_bytes"], 2000)
		self.assertNotIn(blob, [c["blob_id"] for c in engine.gc_claim(50)["delete"]])
		self.release(copy["id"])
		self.assertEqual(frappe.db.get_value("Cloudy Blob", blob, "state"), "releasing")
		self.assertEqual(engine.usage(self.user)["used_bytes"], 0)

	def test_repeated_and_foreign_deletions_change_nothing(self):
		other = make_user("bystander")
		theirs, their_ref = self.stored(user=other, size=3000)
		_, ref = self.stored(size=1000)
		self.release(ref)
		with self.assertRaises(Exception):
			self.release(ref)  # already gone: refused, not counted twice
		frappe.db.rollback()
		with self.assertRaises(Exception):
			self.release(their_ref)  # another account's reference: not found
		frappe.db.rollback()
		self.assertEqual(engine.usage(self.user)["used_bytes"], 0)
		self.assertEqual(engine.usage(other)["used_bytes"], 3000)
		self.assertEqual(frappe.db.get_value("Cloudy Blob", theirs, "state"), "committed")

	def test_a_released_file_is_never_referenced_again(self):
		blob, ref = self.stored(size=1200)
		sha = frappe.db.get_value("Cloudy Blob", blob, "sha256")
		self.release(ref)
		again = self.ticket(size=1200, sha=sha)
		self.assertFalse(again.get("deduplicated"))  # a new upload stores new bytes
		with self.assertRaises(Exception):
			engine.adopt_blob(self.user, blob, "drive", "x.bin", None)
		self.assertEqual(engine.unreferenced_blobs(self.user), [])

	def test_failed_deletion_is_reported_and_retried(self):
		blob, ref = self.stored(size=800)
		self.release(ref)
		engine.gc_done([], [], [], [], [{"blob_id": blob, "error": "permission denied"}])
		u = engine.usage(self.user)["cleanup"]
		self.assertEqual((u["releasing_files"], u["failed_files"], u["error"]), (1, 1, "permission denied"))
		self.assertIn(blob, [c["blob_id"] for c in engine.gc_claim(50)["delete"]])  # claimed again
		engine.gc_done([], [], [], [blob], [])
		engine.gc_done([], [], [], [blob], [])  # a repeated report is harmless
		self.assertEqual(frappe.db.get_value("Cloudy Blob", blob, "state"), "deleted")
		self.assertEqual(engine.usage(self.user)["cleanup"]["failed_files"], 0)

	def test_deletion_waits_for_a_running_media_job(self):
		from frappe.utils import add_to_date, now_datetime

		sha = hashlib.sha256(uuid.uuid4().bytes).hexdigest()
		up = self.ticket(size=600, sha=sha, app="lens", content_type="image/png")
		intent, done = self.finish(up["upload_id"], size=600, sha=sha)
		blob, ref = intent["blob_id"], done["ref_id"]
		self.assertTrue(frappe.db.exists("Cloudy Media Item", blob))
		frappe.db.set_value("Cloudy Media Item", blob, "leased_until", add_to_date(now_datetime(), minutes=5))
		self.release(ref)
		self.assertNotIn(blob, [c["blob_id"] for c in engine.gc_claim(50)["delete"]])
		frappe.db.set_value("Cloudy Media Item", blob, "leased_until", None)
		self.assertIn(blob, [c["blob_id"] for c in engine.gc_claim(50)["delete"]])

	def test_backlog_release_is_scoped_to_one_account(self):
		other = make_user("later")
		mine, ref = self.stored(size=700)
		theirs, their_ref = self.stored(user=other, size=900)
		kept, _ = self.stored(size=300)
		engine.delete_ref(self.user, ref)  # the previous policy: waits for the grace period
		engine.delete_ref(other, their_ref)
		self.assertEqual(engine.usage(self.user)["used_bytes"], 1000)
		result = engine.release_unreferenced(self.user)
		self.assertEqual((result["released"], result["bytes"]), (1, 700))
		self.assertEqual(frappe.db.get_value("Cloudy Blob", mine, "state"), "releasing")
		self.assertEqual(frappe.db.get_value("Cloudy Blob", theirs, "state"), "gc_candidate")
		self.assertEqual(frappe.db.get_value("Cloudy Blob", kept, "state"), "committed")
		self.assertEqual(engine.usage(self.user)["used_bytes"], 300)
		self.assertEqual(engine.usage(other)["used_bytes"], 900)

	def test_account_deletion_path_keeps_the_grace_period(self):
		blob, ref = self.stored(size=500)
		engine.drop_ref(self.user, ref)  # no release: what account deletion does
		frappe.db.commit()
		self.assertEqual(frappe.db.get_value("Cloudy Blob", blob, "state"), "gc_candidate")
		self.assertEqual(engine.gc_claim(50)["quarantine"], [])


class TestSummaryV2(test_storage.StorageCase):
	"""Storage summary v2 (2026-12-18): the account's own available space, never the server's figures for
	ordinary users; volumes as the filesystem reports them for administrators."""

	GB = test_storage.GB

	def volume(self, free, used=None, reserved=None):
		engine.report_volume(
			{
				"ready": True,
				"writable": True,
				"total_bytes": 1000 * self.GB,
				"free_bytes": free,
				"floor_bytes": 50 * self.GB,
				"used_bytes": used if used is not None else 1000 * self.GB - free,
				"reserved_bytes": reserved or 0,
				"storage_id": "test",
				"fs_uuid": "test",
			}
		)

	def stored(self, size):
		sha = hashlib.sha256(uuid.uuid4().bytes).hexdigest()
		up = self.ticket(size=size, sha=sha, app="drive")
		self.finish(up["upload_id"], size=size, sha=sha)

	def test_ordinary_user_sees_own_available_space_not_the_server_disk(self):
		self.volume(free=300 * self.GB)
		self.stored(4000)
		status, body = call("GET", "storage/usage", as_user=self.user)
		self.assertEqual(status, 200)
		self.assertIsNone(body["disk"])
		self.assertNotIn("server", body["summary"])
		account = body["summary"]["account"]
		self.assertEqual(body["summary"]["version"], 2)
		self.assertEqual(account["used_bytes"], 4000)
		# No quota: what the server can still accept above its reserve floor.
		self.assertEqual((account["available_bytes"], account["limited_by"]), (250 * self.GB, "server"))
		self.assertEqual(account["apps"]["drive"]["stored_bytes"], 4000)

	def test_quota_limits_available_space_when_smaller(self):
		self.volume(free=300 * self.GB)
		frappe.db.set_value("Cloudy Account", {"user": self.user}, "quota_bytes", 10_000)
		self.stored(4000)
		account = engine.summary(self.user, engine.usage(self.user), admin=False)["account"]
		self.assertEqual((account["available_bytes"], account["limited_by"]), (6000, "quota"))
		self.assertEqual(account["quota_bytes"], 10_000)

	def test_full_server_leaves_no_room_whatever_the_quota(self):
		self.volume(free=40 * self.GB)  # below the 50 GB floor
		frappe.db.set_value("Cloudy Account", {"user": self.user}, "quota_bytes", 900 * self.GB)
		account = engine.summary(self.user, engine.usage(self.user), admin=False)["account"]
		self.assertEqual((account["available_bytes"], account["limited_by"]), (0, "server"))

	def test_administrator_gets_volume_figures(self):
		admin = make_user("storeadmin", admin=True)
		self.volume(free=300 * self.GB, used=690 * self.GB, reserved=10 * self.GB)
		self.stored(4000)
		status, body = call("GET", "storage/usage", as_user=admin)
		self.assertEqual(status, 200)
		self.assertEqual(body["disk"]["total_bytes"], 1000 * self.GB)
		vol = body["summary"]["server"]["volumes"][0]
		self.assertEqual(vol["role"], "primary")
		self.assertEqual(
			vol["used_bytes"] + vol["fs_reserved_bytes"] + vol["available_bytes"], vol["total_bytes"]
		)
		self.assertGreaterEqual(vol["originals_bytes"], 4000)
		self.assertEqual(vol["other_bytes"], vol["used_bytes"] - vol["originals_bytes"])
		self.assertFalse(body["summary"]["server"]["backup_disk"]["counted_as_space"])

	def test_older_transfer_service_without_used_bytes_reports_unknown(self):
		engine.report_volume(
			{
				"ready": True,
				"writable": True,
				"total_bytes": 1000 * self.GB,
				"free_bytes": 300 * self.GB,
				"floor_bytes": 50 * self.GB,
				"storage_id": "test",
				"fs_uuid": "test",
			}
		)
		vol = engine.server_storage()["volumes"][0]
		self.assertIsNone(vol["used_bytes"])
		self.assertIsNone(vol["other_bytes"])
		self.assertEqual(vol["available_bytes"], 300 * self.GB)
