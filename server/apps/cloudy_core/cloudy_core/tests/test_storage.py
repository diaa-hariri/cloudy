"""Storage engine decisions (reservations, upload sessions, Blobs, references, GC) and the internal
API's service authentication. Bytes are not involved here: the transfer service and the end-to-end
transfer suite cover them."""

import base64
import hashlib
import hmac
import json
import time
import uuid
from types import SimpleNamespace

import frappe
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from frappe.tests import IntegrationTestCase
from frappe.utils import add_to_date, cint, now_datetime

from cloudy_core.api.router import ApiError
from cloudy_core.storage import VOLUME, engine, media, signing, status
from cloudy_core.tests.utils import call, cleanup, make_user
from cloudy_core.timeutil import to_iso, to_system

GB = 1_000_000_000
SHA = "ab" * 32


def b64url_decode(value: str) -> bytes:
	return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


class StorageCase(IntegrationTestCase):
	def setUp(self):
		self.key = Ed25519PrivateKey.generate()
		self.secret = b"s" * 32
		frappe.local.conf.cloudy_transfer_signing_key = base64.b64encode(
			self.key.private_bytes_raw()
		).decode()
		frappe.local.conf.cloudy_transfer_service_secret = base64.b64encode(self.secret).decode()
		self.report(free=500 * GB)
		self.user = make_user("store")

	def tearDown(self):
		cleanup()  # rolls back first, then removes the synthetic accounts and their storage rows
		frappe.db.delete("Cloudy Storage Volume", VOLUME)
		frappe.db.commit()
		frappe.local.conf.pop("cloudy_transfer_signing_key", None)
		frappe.local.conf.pop("cloudy_transfer_service_secret", None)

	def report(self, free, writable=True):
		engine.report_volume(
			{
				"ready": True,
				"writable": writable,
				"total_bytes": 1000 * GB,
				"free_bytes": free,
				"floor_bytes": 50 * GB,
				"storage_id": "test",
				"fs_uuid": "test",
			}
		)

	def ticket(
		self,
		user=None,
		size=1000,
		sha=None,
		app="drive",
		device=None,
		epoch=1,
		content_type=None,
		filename=None,
	):
		return engine.create_upload(
			user or self.user,
			device,
			epoch,
			app,
			filename or "file.bin",
			size,
			content_type or "application/octet-stream",
			sha,
		)

	def finish(self, upload_id, size=1000, sha=SHA):
		engine.open_upload(upload_id, size)
		engine.check_upload(upload_id)
		intent = engine.intent(upload_id, size, sha, False)
		return intent, engine.commit(upload_id, intent["blob_id"])


class TestTicketsAndReservations(StorageCase):
	def test_ticket_is_signed_and_bound_to_the_upload(self):
		result = self.ticket(size=1234, sha=SHA)
		_, payload, sig = result["ticket"].split(".")
		self.key.public_key().verify(b64url_decode(sig), f"c1.{payload}".encode())
		claims = json.loads(b64url_decode(payload))
		self.assertEqual(
			(claims["typ"], claims["jti"], claims["sub"], claims["size"], claims["sha256"]),
			("upload", result["upload_id"], self.user, 1234, SHA),
		)
		self.assertLessEqual(claims["exp"] - time.time(), 15 * 60 + 5)
		res = frappe.db.get_value(
			"Cloudy Storage Reservation", claims["res"], ["bytes", "state", "upload"], as_dict=True
		)
		self.assertEqual((res.bytes, res.state, res.upload), (1234, "active", result["upload_id"]))

	def test_quota_counts_usage_and_active_reservations(self):
		account = frappe.get_doc("Cloudy Account", {"user": self.user})
		account.db_set("quota_bytes", 2500)
		self.ticket(size=1000)
		self.ticket(size=1000)
		with self.assertRaises(ApiError) as e:
			self.ticket(size=1000)
		self.assertEqual((e.exception.status, e.exception.code), (413, "quota_exceeded"))
		self.assertEqual(engine.usage(self.user)["reserved_bytes"], 2000)

	def test_size_limit_parallel_limit_and_volume_capacity(self):
		with self.assertRaises(ApiError) as e:
			self.ticket(size=65 * GB)
		self.assertEqual(e.exception.code, "file_too_large")
		for _ in range(4):
			self.ticket(size=10)
		with self.assertRaises(ApiError) as e:
			self.ticket(size=10)
		self.assertEqual(e.exception.code, "too_many_uploads")
		other = make_user("cap")
		self.report(free=50 * GB + 100)  # just above the floor
		with self.assertRaises(ApiError) as e:
			self.ticket(user=other, size=200)
		self.assertEqual((e.exception.status, e.exception.code), (507, "insufficient_storage"))

	def test_abandoned_tickets_and_idle_uploads_do_not_block_new_uploads(self):
		# The 2026-12-09 stall: four tickets whose answers the app never received held every slot for 15 min.
		tickets = [self.ticket(size=10)["upload_id"] for _ in range(4)]
		with self.assertRaises(ApiError):
			self.ticket(size=10)
		old = frappe.utils.add_to_date(frappe.utils.now_datetime(), minutes=-3)
		for name in tickets[:3]:
			frappe.db.set_value("Cloudy Upload Session", name, "creation", old, update_modified=False)
		frappe.db.set_value(
			"Cloudy Upload Session",
			tickets[3],
			{"state": "open", "last_activity_at": frappe.utils.add_to_date(old, minutes=-3)},
		)
		self.ticket(size=10)  # a slot again; the old tickets stay valid until they expire
		self.assertEqual(frappe.db.get_value("Cloudy Upload Session", tickets[0], "state"), "ticketed")
		self.assertEqual(engine.usage(self.user)["reserved_bytes"], 50)

	def test_fails_closed_without_a_fresh_writable_volume_report(self):
		self.report(free=500 * GB, writable=False)
		with self.assertRaises(ApiError) as e:
			self.ticket()
		self.assertEqual((e.exception.status, e.exception.code), (503, "storage_unavailable"))
		self.report(free=500 * GB)
		frappe.db.set_value(
			"Cloudy Storage Volume", VOLUME, "checked_at", add_to_date(now_datetime(), minutes=-5)
		)
		self.assertEqual(status()["reason"], "storage_report_stale")
		with self.assertRaises(ApiError):
			self.ticket()
		frappe.db.delete("Cloudy Storage Volume", VOLUME)
		self.assertEqual(
			status(),
			{"configured": True, "ready": False, "writable": False, "reason": "storage_not_reported"},
		)


class TestUploadLifecycle(StorageCase):
	def test_commit_creates_reference_consumes_reservation_and_counts_usage(self):
		up = self.ticket(sha=SHA)
		intent, done = self.finish(up["upload_id"])
		self.assertFalse(intent["dedup"])
		self.assertEqual(engine.commit(up["upload_id"], intent["blob_id"]), done)  # idempotent retry
		blob = frappe.db.get_value("Cloudy Blob", intent["blob_id"], ["state", "ref_count"], as_dict=True)
		self.assertEqual((blob.state, blob.ref_count), ("committed", 1))
		self.assertEqual(
			engine.usage(self.user),
			{
				"quota_bytes": None,
				"used_bytes": 1000,
				"reserved_bytes": 0,
				"by_app": {
					"lens": 0,
					"drive": 1000,
					"flow": 0,
					"other": 0,
					"trash": {"lens": 0, "drive": 0},
					"kinds": {"lens": {"photos": 0, "videos": 0}, "drive": {"documents": 1000, "media": 0}},
					# Engine-level ref without a Drive file: no Drive version to count before deduplication.
					"logical": {"lens": 0, "drive": 0, "flow": 0},
				},
				"cleanup": {
					"bytes": 0,
					"files": 0,
					"freed_by": None,
					"releasing_bytes": 0,
					"releasing_files": 0,
					"failed_files": 0,
					"error": None,
				},
			},
		)
		self.assertEqual(frappe.db.count("Cloudy Object Ref", {"blob": intent["blob_id"]}), 1)

	def test_ticket_is_single_use_and_size_bound(self):
		up = self.ticket()
		with self.assertRaises(ApiError) as e:
			engine.open_upload(up["upload_id"], 999)
		self.assertEqual(e.exception.code, "size_mismatch")
		engine.open_upload(up["upload_id"], 1000)
		with self.assertRaises(ApiError) as e:
			engine.open_upload(up["upload_id"], 1000)
		self.assertEqual(e.exception.code, "ticket_used")

	def test_same_owner_deduplicates_other_owners_never(self):
		first = self.ticket(sha=SHA)
		self.finish(first["upload_id"])
		again = self.ticket(sha=SHA)  # declared hash: no upload needed
		self.assertTrue(again["deduplicated"])
		second = self.ticket()  # undeclared hash: deduplicated at finalisation
		intent, _ = self.finish(second["upload_id"])
		self.assertTrue(intent["dedup"])
		other = make_user("other")
		theirs = self.ticket(user=other, sha=SHA)
		self.assertNotIn("deduplicated", theirs)
		intent, _ = self.finish(theirs["upload_id"])
		self.assertFalse(intent["dedup"])
		self.assertEqual(frappe.db.count("Cloudy Blob", {"sha256": SHA}), 2)
		self.assertEqual(engine.usage(self.user)["used_bytes"], 1000)  # counted once per owner

	def test_device_revocation_stops_uploads_and_releases_reservations(self):
		from cloudy_core.identity import devices

		device = frappe.get_doc(
			{"doctype": "Cloudy Device", "user": self.user, "label": "Phone", "status": "active"}
		).insert(ignore_permissions=True)
		up = self.ticket(device=device.name)
		engine.open_upload(up["upload_id"], 1000)
		devices.revoke(device, "test")
		with self.assertRaises(ApiError) as e:
			engine.check_upload(up["upload_id"])
		self.assertEqual(e.exception.status, 403)
		session = frappe.db.get_value(
			"Cloudy Upload Session", up["upload_id"], ["state", "reservation"], as_dict=True
		)
		self.assertEqual(session.state, "revoked")
		self.assertEqual(
			frappe.db.get_value("Cloudy Storage Reservation", session.reservation, "state"), "released"
		)

	def test_signing_out_everywhere_and_losing_app_access_revoke_uploads(self):
		from cloudy_core.identity import accounts, sessions

		up = self.ticket()
		engine.open_upload(up["upload_id"], 1000)
		sessions.end_all(self.user, reason="test")
		self.assertEqual(frappe.db.get_value("Cloudy Upload Session", up["upload_id"], "state"), "revoked")
		epoch = frappe.db.get_value("Cloudy Account", {"user": self.user}, "session_epoch")
		up = self.ticket(epoch=epoch)
		engine.open_upload(up["upload_id"], 1000)
		accounts.set_access(self.user, apps={"drive": False})
		with self.assertRaises(ApiError):
			engine.intent(up["upload_id"], 1000, SHA, False)

	def test_expiry_releases_unused_tickets_and_idle_uploads(self):
		unused, idle = self.ticket(), self.ticket()
		engine.open_upload(idle["upload_id"], 1000)
		frappe.db.set_value(
			"Cloudy Upload Session",
			unused["upload_id"],
			"ticket_expires_at",
			add_to_date(now_datetime(), minutes=-1),
		)
		frappe.db.set_value(
			"Cloudy Upload Session",
			idle["upload_id"],
			"last_activity_at",
			add_to_date(now_datetime(), days=-2),
		)
		self.assertEqual(engine.expire_uploads(), 2)
		self.assertEqual(engine.usage(self.user)["reserved_bytes"], 0)

	def test_failure_marks_the_pending_blob_failed(self):
		up = self.ticket()
		engine.open_upload(up["upload_id"], 1000)
		intent = engine.intent(up["upload_id"], 1000, SHA, False)
		engine.fail_upload(up["upload_id"], "checksum_mismatch")
		self.assertEqual(frappe.db.get_value("Cloudy Blob", intent["blob_id"], "state"), "failed")
		with self.assertRaises(ApiError):
			engine.commit(up["upload_id"], intent["blob_id"])


class TestReferencesAndGarbageCollection(StorageCase):
	def committed(self, sha=SHA):
		up = self.ticket(sha=sha)
		intent, done = self.finish(up["upload_id"], sha=sha)
		return intent["blob_id"], done["ref_id"]

	def test_blob_lives_while_either_app_references_it(self):
		blob, ref = self.committed()
		copy = engine.copy_ref(self.user, ref, "lens")
		engine.delete_ref(self.user, ref)
		self.assertEqual(frappe.db.get_value("Cloudy Blob", blob, ["state", "ref_count"]), ("committed", 1))
		engine.delete_ref(self.user, copy["id"])
		self.assertEqual(frappe.db.get_value("Cloudy Blob", blob, "state"), "gc_candidate")

	def test_gc_respects_grace_and_a_reference_created_meanwhile(self):
		blob, ref = self.committed()
		engine.delete_ref(self.user, ref)
		self.assertEqual(engine.gc_claim(10)["quarantine"], [])  # within the grace period
		frappe.db.set_value("Cloudy Blob", blob, "gc_marked_at", add_to_date(now_datetime(), days=-2))
		# A deduplicated upload references the candidate again before GC runs: it must survive.
		again = self.ticket(sha=SHA)
		self.assertTrue(again["deduplicated"])
		self.assertEqual(engine.gc_claim(10)["quarantine"], [])
		self.assertEqual(frappe.db.get_value("Cloudy Blob", blob, "state"), "committed")

	def test_gc_quarantines_then_purges_and_releases_usage(self):
		blob, ref = self.committed()
		engine.delete_ref(self.user, ref)
		frappe.db.set_value("Cloudy Blob", blob, "gc_marked_at", add_to_date(now_datetime(), days=-2))
		claim = engine.gc_claim(10)
		self.assertEqual([c["blob_id"] for c in claim["quarantine"]], [blob])
		self.assertEqual(engine.usage(self.user)["used_bytes"], 0)
		with self.assertRaises(ApiError):  # a quarantining Blob can no longer be referenced
			engine.copy_ref(self.user, ref, "drive")
		engine.gc_done([blob], [], [])
		frappe.db.set_value("Cloudy Blob", blob, "quarantined_at", add_to_date(now_datetime(), days=-30))
		self.assertEqual([c["blob_id"] for c in engine.gc_claim(10)["purge"]], [blob])
		engine.gc_done([], [blob], [])
		self.assertEqual(frappe.db.get_value("Cloudy Blob", blob, "state"), "deleted")

	def test_gc_pause_for_backups(self):
		self.assertTrue(engine.pause_gc(60)["settled"])
		self.assertTrue(engine.gc_claim(10)["paused"])
		engine.resume_gc()
		self.assertFalse(engine.gc_claim(10)["paused"])

	# --- Durable storage holds (A4) ----------------------------------------------------------------

	def test_a_hold_survives_a_cache_flush(self):
		from cloudy_core.storage import holds

		h = holds.acquire("backup", 600, note="test")["hold"]
		try:
			frappe.cache.flushall()  # memory pressure or a Redis restart must not end the hold
			self.assertTrue(engine.gc_claim(10)["paused"])
		finally:
			holds.release(h)
		self.assertFalse(engine.gc_claim(10)["paused"])

	def test_an_expired_hold_no_longer_blocks(self):
		"""A crashed holder never releases: its hold ends at its expiry."""
		from cloudy_core.storage import holds

		h = holds.acquire("backup", 600)["hold"]
		frappe.db.set_value("Cloudy Storage Hold", h, "expires_at", add_to_date(now_datetime(), seconds=-1))
		try:
			self.assertFalse(engine.gc_claim(10)["paused"])
		finally:
			holds.release(h)

	def test_a_running_claim_makes_others_skip_and_the_hold_wait(self):
		import pymysql  # a second database session holds the claim lock, like a running claim

		from cloudy_core.storage import holds

		conf = frappe.conf
		conn = pymysql.connect(
			host=conf.db_host or "localhost",
			port=cint(conf.db_port or 3306),
			user=conf.db_user or conf.db_name,
			password=conf.db_password,
			database=conf.db_name,
		)
		try:
			with conn.cursor() as cur:
				cur.execute("select get_lock(%s, 0)", holds._lock_name())
			self.assertEqual(engine.gc_claim(10)["quarantine"], [])
			self.assertTrue(engine.gc_claim(10)["paused"])
			started = time.monotonic()
			got = holds.acquire("backup", 600, wait=2)
			self.assertFalse(got["settled"])
			self.assertGreaterEqual(time.monotonic() - started, 1.5)
			holds.release(got["hold"])
		finally:
			conn.close()  # a crashed claim releases its lock with its connection
		self.assertFalse(engine.gc_claim(10)["paused"])

	def test_the_hold_waits_for_files_handed_out_before_it(self):
		from cloudy_core.storage import holds

		blob, ref = self.committed()
		engine.delete_ref(self.user, ref)
		self.past(blob)
		self.assertEqual([c["blob_id"] for c in engine.gc_claim(10)["quarantine"]], [blob])
		try:
			got = holds.acquire("backup", 600, wait=1)  # transfer has not moved the file yet
			self.assertFalse(got["settled"])
			self.assertEqual(got["in_flight"], 1)
			holds.release(got["hold"])
			engine.gc_done([blob], [], [])
			got = holds.acquire("backup", 600, wait=1)
			self.assertTrue(got["settled"])
			holds.release(got["hold"])
		finally:
			frappe.db.set_value("Cloudy Blob", blob, "state", "deleted")
			frappe.db.commit()

	def test_only_one_migration_at_a_time_and_scans_started_before_it_stand_down(self):
		from cloudy_core.storage import holds

		before = now_datetime()
		h = holds.acquire("migration", 600)["hold"]
		try:
			with self.assertRaises(frappe.ValidationError):
				holds.acquire("migration", 600)
			self.assertEqual(holds.acquire("migration", 900, name=h)["hold"], h)  # renewal
			self.assertTrue(holds.held_since(before))
		finally:
			holds.release(h)
		self.assertTrue(holds.held_since(before))  # taken after the scan started: its view is stale
		self.assertFalse(holds.held_since(add_to_date(now_datetime(), seconds=1)))

	# --- Collector robustness (storage review of 2026-12-12) -------------------------------------

	def past(self, blob, field="gc_marked_at", days=-2):
		frappe.db.set_value("Cloudy Blob", blob, field, add_to_date(now_datetime(), days=days))
		frappe.db.commit()

	def erase(self, user):
		"""What account_deletion.purge leaves behind: Blobs whose owner has no User and no account."""
		frappe.db.delete("Cloudy Account", {"user": user})
		frappe.delete_doc("User", user, ignore_permissions=True, force=True, delete_permanently=True)
		frappe.db.commit()
		self.addCleanup(self.forget_owner, user)

	@staticmethod
	def forget_owner(user):
		blobs = frappe.get_all("Cloudy Blob", filters={"user": user}, pluck="name")
		if blobs:
			frappe.db.delete("Cloudy Media Item", {"name": ["in", blobs]})
		for doctype in (
			"Cloudy Object Ref",
			"Cloudy Upload Session",
			"Cloudy Storage Reservation",
			"Cloudy Blob",
		):
			frappe.db.delete(doctype, {"user": user})
		frappe.db.commit()

	def test_account_deletion_then_gc_quarantines_and_purges_the_files(self):
		from cloudy_core import account_deletion

		blob, ref = self.committed()
		lens = engine.copy_ref(self.user, ref, "lens")["id"]  # one file shared by Lens and Drive
		frappe.db.set_value(
			"Cloudy Account", {"user": self.user}, "deletion_due_at", add_to_date(now_datetime(), days=-1)
		)
		frappe.db.set_value("User", self.user, "enabled", 0)
		user = self.user
		account_deletion.purge(user)
		frappe.db.commit()
		self.addCleanup(self.forget_owner, user)
		self.assertFalse(frappe.db.exists("User", user))
		self.assertFalse(frappe.db.exists("Cloudy Object Ref", lens))
		self.assertEqual(
			frappe.db.get_value("Cloudy Blob", blob, ["state", "ref_count"]), ("gc_candidate", 0)
		)
		self.assertEqual(engine.gc_claim(10)["quarantine"], [])  # within the grace period
		self.past(blob)
		claim = engine.gc_claim(10)  # failed with validation_error before the fix
		self.assertEqual([c["blob_id"] for c in claim["quarantine"]], [blob])
		self.assertFalse(frappe.db.exists("Cloudy Account", {"user": user}))  # never re-created
		engine.gc_done([blob], [], [])
		self.assertEqual(frappe.db.get_value("Cloudy Blob", blob, "state"), "quarantined")
		self.assertEqual(engine.gc_claim(10)["purge"], [])  # within the quarantine retention
		self.past(blob, "quarantined_at", -30)
		self.assertEqual([c["blob_id"] for c in engine.gc_claim(10)["purge"]], [blob])
		engine.gc_done([], [blob], [])
		self.assertEqual(frappe.db.get_value("Cloudy Blob", blob, "state"), "deleted")

	def test_files_deleted_for_good_are_deleted_after_their_owner_is_erased(self):
		blob, ref = self.committed()
		engine.drop_ref(self.user, ref, release=True)
		frappe.db.commit()
		self.assertEqual(frappe.db.get_value("Cloudy Blob", blob, "state"), "releasing")
		self.erase(self.user)
		self.assertEqual([c["blob_id"] for c in engine.gc_claim(10)["delete"]], [blob])
		engine.gc_done([], [], [], deleted=[blob])
		self.assertEqual(frappe.db.get_value("Cloudy Blob", blob, "state"), "deleted")

	def test_a_referenced_file_of_an_erased_owner_is_never_collected(self):
		blob, _ = self.committed()  # its reference stays (an interrupted erasure)
		user = self.user
		frappe.db.set_value("Cloudy Blob", blob, {"state": "gc_candidate", "ref_count": 0})
		self.past(blob)
		self.erase(user)
		self.assertEqual(engine.gc_claim(10)["quarantine"], [])
		self.assertEqual(frappe.db.get_value("Cloudy Blob", blob, ["state", "ref_count"]), ("committed", 1))
		frappe.db.set_value("Cloudy Blob", blob, "state", "releasing")
		frappe.db.commit()
		self.assertEqual(engine.gc_claim(10)["delete"], [])  # released by mistake: restored instead
		self.assertEqual(frappe.db.get_value("Cloudy Blob", blob, "state"), "committed")

	def test_one_failing_item_does_not_block_the_others(self):
		from unittest import mock

		bad, bad_ref = self.committed(sha="01" * 32)
		good, good_ref = self.committed(sha="02" * 32)
		for ref in (bad_ref, good_ref):
			engine.delete_ref(self.user, ref)
		self.past(bad, days=-3)  # claimed first
		self.past(good)
		recount = engine._recount

		def broken(name):
			if name == bad:
				raise RuntimeError("damaged record")
			return recount(name)

		with mock.patch.object(engine, "_recount", broken):
			claim = engine.gc_claim(10)
		self.assertEqual([c["blob_id"] for c in claim["quarantine"]], [good])
		state, marked = frappe.db.get_value("Cloudy Blob", bad, ["state", "gc_marked_at"])
		self.assertEqual(state, "gc_candidate")  # untouched, rolled back to its savepoint
		self.assertGreater(marked, add_to_date(now_datetime(), minutes=-5))  # behind the others
		self.assertTrue(frappe.db.exists("Error Log", {"reference_name": bad}))

		# The same for files deleted for good: the failure is recorded and others are claimed.
		one, one_ref = self.committed(sha="03" * 32)
		two, two_ref = self.committed(sha="04" * 32)
		for ref in (one_ref, two_ref):
			engine.drop_ref(self.user, ref, release=True)
		frappe.db.commit()
		lock = engine._lock_owner

		def failing(user):
			if frappe.flags.get("fail_owner_lock"):
				frappe.flags.fail_owner_lock = False
				raise RuntimeError("damaged owner")
			return lock(user)

		frappe.flags.fail_owner_lock = True
		with mock.patch.object(engine, "_lock_owner", failing):
			deleted = [c["blob_id"] for c in engine.gc_claim(10)["delete"]]
		self.assertEqual(len(deleted), 1)
		failed = ({one, two} - set(deleted)).pop()
		self.assertEqual(
			frappe.db.get_value("Cloudy Blob", failed, ["state", "release_attempts"]), ("releasing", 1)
		)
		self.assertIn("damaged owner", frappe.db.get_value("Cloudy Blob", failed, "release_error"))
		self.assertIn(failed, [c["blob_id"] for c in engine.gc_claim(10)["delete"]])  # retried next pass

	def test_a_concurrency_conflict_retries_the_whole_claim(self):
		from unittest import mock

		blob, ref = self.committed()
		engine.delete_ref(self.user, ref)
		self.past(blob)
		recount, calls = engine._recount, []

		def conflict_once(name):
			calls.append(name)
			if len(calls) == 1:
				raise Exception(1213, "Deadlock found when trying to get lock")
			return recount(name)

		with mock.patch.object(engine, "_recount", conflict_once):
			claim = engine.gc_claim(10)
		self.assertEqual([c["blob_id"] for c in claim["quarantine"]], [blob])
		self.assertEqual(len(calls), 2)
		self.assertFalse(frappe.db.exists("Error Log", {"reference_name": blob}))

	def test_claims_and_results_are_idempotent(self):
		blob, ref = self.committed()
		engine.delete_ref(self.user, ref)
		self.past(blob)
		self.assertEqual(len(engine.gc_claim(10)["quarantine"]), 1)
		self.assertEqual(engine.gc_claim(10)["quarantine"], [])  # already claimed
		engine.gc_done([blob], [], [])
		engine.gc_done([blob], [], [])  # a retried report changes nothing
		self.assertEqual(frappe.db.get_value("Cloudy Blob", blob, "state"), "quarantined")
		self.assertEqual(engine.usage(self.user)["used_bytes"], 0)

	def test_concurrent_claims_never_hand_out_a_file_twice(self):
		import threading

		blobs = []
		for i in range(6):
			blob, ref = self.committed(sha=f"{i + 10:02d}" * 32)
			engine.delete_ref(self.user, ref)
			self.past(blob)
			blobs.append(blob)
		site, sites_path, results, errors = (frappe.local.site, frappe.local.sites_path, [], [])

		def claim():
			try:
				frappe.init(site=site, sites_path=sites_path)
				frappe.connect()
				results.append([c["blob_id"] for c in engine.gc_claim(10)["quarantine"]])
				frappe.db.commit()
			except Exception as e:
				errors.append(e)
			finally:
				frappe.destroy()

		threads = [threading.Thread(target=claim) for _ in range(3)]
		for t in threads:
			t.start()
		for t in threads:
			t.join(60)
		self.assertEqual(errors, [])
		claimed = [b for r in results for b in r]
		self.assertEqual(sorted(claimed), sorted(blobs))  # each exactly once
		frappe.db.rollback()
		self.assertEqual(
			set(frappe.get_all("Cloudy Blob", filters={"name": ["in", blobs]}, pluck="state")),
			{"quarantining"},
		)
		self.assertEqual(engine.usage(self.user)["used_bytes"], 0)

	def test_hold_stops_the_collector(self):
		blob, ref = self.committed()
		engine.drop_ref(self.user, ref, release=True)
		frappe.db.commit()
		frappe.local.conf.cloudy_gc_hold = 1
		try:
			claim = engine.gc_claim(10)
		finally:
			frappe.local.conf.pop("cloudy_gc_hold", None)
		self.assertTrue(claim["paused"] and claim["held"])
		self.assertEqual(claim["delete"], [])
		self.assertEqual(frappe.db.get_value("Cloudy Blob", blob, "state"), "releasing")

	def test_dry_run_report_classifies_without_writing(self):
		from cloudy_core.storage import gc_report

		blob, ref = self.committed()
		engine.drop_ref(self.user, ref, release=True)
		frappe.db.commit()
		key = frappe.db.get_value("Cloudy Blob", blob, "object_key")
		self.erase(self.user)
		before = frappe.db.get_value("Cloudy Blob", blob, ["state", "modified", "release_attempts"])
		report = gc_report.collect(keys={key})
		self.assertIn(
			("released (delete bytes now)", "synthetic (erased)"),
			{(g["action"], g["owner"]) for g in report["groups"]},
		)
		self.assertGreaterEqual(report["checks"]["bytes present on disk"], 1)
		self.assertNotIn(self.user, frappe.as_json(report))
		self.assertEqual(
			frappe.db.get_value("Cloudy Blob", blob, ["state", "modified", "release_attempts"]), before
		)

	def test_reconcile_reports_unknown_and_missing_objects(self):
		blob, _ = self.committed()
		key = frappe.db.get_value("Cloudy Blob", blob, "object_key")
		stranger = str(uuid.uuid4())
		started = add_to_date(now_datetime(), seconds=5)
		self.assertEqual(engine.reconcile_objects([key, stranger], started)["unknown"], [stranger])
		self.assertEqual(engine.reconcile_objects([], started)["missing"], [blob])
		self.assertEqual(frappe.db.get_value("Cloudy Blob", blob, "state"), "missing")

	def test_download_access_checks_owner_state_and_revocation(self):
		blob, ref = self.committed()
		key = frappe.db.get_value("Cloudy Blob", blob, "object_key")
		engine.check_access(ref, key, self.user, "", 1)
		other = make_user("intruder")
		for args in ((ref, key, other, "", 1), (ref, str(uuid.uuid4()), self.user, "", 1)):
			with self.assertRaises(ApiError):
				engine.check_access(*args)
		with self.assertRaises(ApiError) as e:
			engine.check_access(ref, key, self.user, "", 2)  # older session epoch
		self.assertEqual(e.exception.code, "download_revoked")

	def test_download_links_say_size_and_checksum(self):
		_, ref = self.committed()
		status_code, body = call("POST", f"storage/refs/{ref}/download", {}, as_user=self.user)
		self.assertEqual((status_code, body["size"], body["sha256"]), (200, 1000, SHA))

	def test_other_names_of_a_type_are_kept_under_one(self):
		from cloudy_core.api.storage import clean_content_type

		for name in ("video/avi", "Video/AVI; x=1", "video/msvideo", "video/x-msvideo"):
			self.assertEqual(clean_content_type(name), "video/x-msvideo", name)
			self.assertEqual(media.kind_of(clean_content_type(name)), "video", name)
		# Only these names: nothing else becomes a video.
		for name in ("application/avi", "video/avi2", "video/avi/x", "avi", "text/html", None):
			self.assertNotEqual(media.kind_of(clean_content_type(name)), "video", name)
		self.assertEqual(clean_content_type("video/avi\r\nX: 1"), "application/octet-stream")

	def test_other_users_references_are_invisible(self):
		_, ref = self.committed()
		other = make_user("peer")
		for method, path in (
			("GET", f"storage/refs/{ref}"),
			("DELETE", f"storage/refs/{ref}"),
			("POST", f"storage/refs/{ref}/download"),
		):
			status_code, body = call(method, path, {} if method == "POST" else None, as_user=other)
			self.assertEqual((status_code, body["code"]), (404, "not_found"), path)


class TestLayoutAndRelocation(StorageCase):
	"""Physical layout of 2026-12-12: photos and videos by account and capture date, other files on the
	random tail of the key; moves are link, switch, unlink (storage/relocate.py)."""

	def stored(self, filename="IMG_0001.HEIC", content_type="image/heic", sha=SHA):
		up = self.ticket(sha=sha, content_type=content_type, filename=filename)
		intent, done = self.finish(up["upload_id"], sha=sha)
		return intent, done

	def account(self):
		return frappe.db.get_value("Cloudy Account", {"user": self.user}, "name")

	def test_photos_go_to_the_library_and_other_files_to_random_shards(self):
		from cloudy_core.storage import layout

		intent, _ = self.stored()
		key = intent["object_key"]
		today = now_datetime()
		self.assertEqual(
			intent["object_path"],
			f"library/{self.account()}/{today:%Y/%m/%d}/{key}.heic",  # no capture date known: upload time
		)
		self.assertTrue(layout.valid_rel(key, intent["object_path"]))
		doc, _ = self.stored(
			filename="notes.txt", content_type="text/plain", sha=hashlib.sha256(b"n").hexdigest()
		)
		self.assertEqual(
			doc["object_path"],
			f"objects/{doc['object_key'][32:34]}/{doc['object_key'][34:36]}/{doc['object_key']}",
		)
		self.assertIsNone(frappe.db.get_value("Cloudy Blob", doc["blob_id"], "storage_target") or None)

	def test_names_never_come_from_the_client(self):
		from cloudy_core.storage import layout

		key = "019b1f2e-3c4d-7a5b-8c6d-0123456789ab"
		for name, ctype, ext in [
			("../../etc/passwd.JPG", "image/jpeg", "jpg"),
			("photo", "image/jpeg", "jpg"),
			("evil.ph p", "image/png", "png"),
			("clip.MOV", "video/quicktime", "mov"),
			("x." + "a" * 40, "video/mp4", "mp4"),
			("Ünïcødé.HEİC", "image/heic", "heic"),
			("noext", "application/x-unknown", ""),
		]:
			self.assertEqual(layout.extension(name, ctype), ext, name)
		self.assertFalse(layout.valid_rel(key, f"library/{key}/2024/02/29/{key}.jpg/../../x"))
		self.assertFalse(layout.valid_rel(key, "objects/aa/bb/" + key))
		self.assertTrue(layout.valid_rel(key, layout.legacy_rel(key)))
		self.assertTrue(layout.valid_rel(key, layout.opaque_rel(key)))

	def test_implausible_dates_fall_back(self):
		from cloudy_core.storage import layout

		self.assertIsNone(layout._plausible("1601-01-01 00:00:00"))
		self.assertIsNone(layout._plausible("not a date"))
		self.assertEqual(layout._plausible("2019-05-04 23:59:59").day, 4)

	def move(self, blob, date):
		frappe.db.set_value("Cloudy Media Item", blob, "taken_at", date)
		from cloudy_core.storage import relocate

		return relocate.request(blob)

	def test_a_date_change_moves_the_file_through_link_switch_unlink(self):
		from cloudy_core.storage import holds, relocate

		intent, done = self.stored()
		blob, key, first = intent["blob_id"], intent["object_key"], intent["object_path"]
		self.assertTrue(frappe.db.exists("Cloudy Media Item", blob))
		target = self.move(blob, "2019-05-04 10:00:00")
		self.assertEqual(target, f"library/{self.account()}/2019/05/04/{key}.heic")
		self.assertIsNone(relocate.request(blob) and None)  # idempotent
		# A backup hold stops moves; a migration hold does not.
		h = holds.acquire("backup", 600, wait=0)["hold"]
		self.assertTrue(relocate.claim(10)["paused"])
		holds.release(h)
		claim = relocate.claim(10)
		self.assertEqual([(i["from"], i["to"]) for i in claim["link"]], [(first, target)])
		self.assertEqual(relocate.claim(10)["link"], [], "a leased move is not handed out twice")
		# The collector waits while the file is being moved.
		engine.delete_ref(self.user, done["ref_id"])
		self.assertTrue(relocate.busy_for_gc(blob))
		frappe.db.set_value("Cloudy Blob", blob, "state", "committed")
		relocate.report([{"blob_id": blob, "from": first, "to": target}], [], [])
		relocate.report([{"blob_id": blob, "from": first, "to": target}], [], [])  # repeated report
		row = frappe.db.get_value(
			"Cloudy Blob", blob, ["storage_path", "storage_prev", "storage_target"], as_dict=True
		)
		self.assertEqual((row.storage_path, row.storage_prev, row.storage_target or ""), (target, first, ""))
		self.assertEqual(relocate.claim(10)["unlink"], [], "the old name stays for the grace period")
		frappe.db.set_value("Cloudy Blob", blob, "storage_prev_since", add_to_date(now_datetime(), hours=-1))
		un = relocate.claim(10)["unlink"]
		self.assertEqual([(u["path"], u["keep"]) for u in un], [(first, target)])
		relocate.report([], [{"blob_id": blob, "path": first}], [])
		self.assertFalse(frappe.db.get_value("Cloudy Blob", blob, "storage_prev"))
		self.assertFalse(relocate.busy_for_gc(blob))

	def test_a_stale_report_and_failures_never_switch_the_record(self):
		from cloudy_core.storage import relocate

		intent, _ = self.stored()
		blob, first = intent["blob_id"], intent["object_path"]
		self.assertTrue(frappe.db.exists("Cloudy Media Item", blob))
		target = self.move(blob, "2018-01-02 03:04:05")
		relocate.report([{"blob_id": blob, "from": "objects/00/00/x", "to": target}], [], [])
		self.assertEqual(frappe.db.get_value("Cloudy Blob", blob, "storage_path"), first)
		relocate.report([{"blob_id": blob, "from": first, "to": "library/../../etc"}], [], [])
		self.assertEqual(frappe.db.get_value("Cloudy Blob", blob, "storage_path"), first)
		relocate.report([], [], [{"blob_id": blob, "error": "EXDEV"}])
		self.assertEqual(relocate.claim(10)["link"], [], "a failed move backs off")
		self.assertEqual(cint(frappe.db.get_value("Cloudy Blob", blob, "relocate_attempts")), 1)

	def test_a_file_the_collector_has_claimed_is_never_an_orphan(self):
		from cloudy_core.storage import layout, reconcile

		intent, _ = self.stored()
		blob, key = intent["blob_id"], intent["object_key"]
		frappe.db.set_value("Cloudy Blob", blob, "state", "quarantining")
		path = layout.effective(key, frappe.db.get_value("Cloudy Blob", blob, "storage_path"))
		started = frappe.utils.add_to_date(frappe.utils.now_datetime(), minutes=-1)
		found = reconcile.check([{"key": key, "path": path, "age": 7200}], started)
		self.assertEqual((found["unknown"], found["stray"]), ([], []))

	def test_an_abandoned_quarantine_claim_neither_blocks_a_hold_nor_is_lost(self):
		from cloudy_core.storage import holds

		intent, _ = self.stored()
		blob = intent["blob_id"]
		frappe.db.set_value("Cloudy Blob", blob, "state", "quarantining")  # claimed; the result was lost
		frappe.db.sql(
			"update `tabCloudy Blob` set modified = %s where name = %s",
			(frappe.utils.add_to_date(frappe.utils.now_datetime(), minutes=-11), blob),
		)
		frappe.db.commit()
		h = holds.acquire("maintenance", 60, wait=2)
		self.assertTrue(h["settled"], "an abandoned claim is not a file in motion")
		holds.release(h["hold"])
		claim = engine.gc_claim(200)
		self.assertIn(blob, [q["blob_id"] for q in claim["quarantine"]])
		h = holds.acquire("maintenance", 60, wait=1)
		self.assertFalse(h["settled"], "handed out again, it is in flight until reported")
		holds.release(h["hold"])
		engine.gc_done(quarantined=[blob], purged=[], missing=[])
		self.assertEqual(frappe.db.get_value("Cloudy Blob", blob, "state"), "quarantined")

	def test_an_existing_installation_migrates_and_rolls_back(self):
		from cloudy_core.storage import layout, relocate

		intent, _ = self.stored()
		blob, key = intent["blob_id"], intent["object_key"]
		frappe.db.set_value(
			"Cloudy Blob", blob, {"storage_path": "", "storage_target": ""}
		)  # a legacy object
		before = relocate.plan()
		self.assertGreaterEqual(
			before["to_move"],
			1,
			(before, frappe.db.get_value("Cloudy Blob", blob, ["state", "storage_path"])),
		)
		self.assertEqual(
			frappe.db.get_value("Cloudy Blob", blob, "storage_target") or "", "", "plan changes nothing"
		)
		relocate.migrate()
		target = frappe.db.get_value("Cloudy Blob", blob, "storage_target")
		self.assertTrue(target.startswith(f"library/{self.account()}/"))
		relocate.migrate()  # resumable: the same target again
		self.assertEqual(frappe.db.get_value("Cloudy Blob", blob, "storage_target"), target)
		relocate.report([{"blob_id": blob, "from": layout.legacy_rel(key), "to": target}], [], [])
		relocate.rollback()
		self.assertEqual(frappe.db.get_value("Cloudy Blob", blob, "storage_target"), layout.legacy_rel(key))
		self.assertGreaterEqual(relocate.active_leases(), 0)

	def test_reconciliation_pages_judge_unknown_stray_and_recent_files(self):
		from cloudy_core.storage import holds, reconcile

		intent, _ = self.stored()
		key, path = intent["object_key"], intent["object_path"]
		started = now_datetime().isoformat()
		other = str(uuid.uuid7())
		found = [
			{"key": key, "path": path, "age": 7200},
			{"key": key, "path": f"objects/{key[32:34]}/{key[34:36]}/{key}", "age": 7200},  # stray
			{"key": other, "path": f"objects/{other[32:34]}/{other[34:36]}/{other}", "age": 7200},
			{"key": str(uuid.uuid7()), "path": "objects/00/00/whatever", "age": 7200},  # not an object path
			{"key": str(uuid.uuid7()), "path": "", "age": 10},  # too young
		]
		out = reconcile.check(found, started)
		self.assertEqual([u["key"] for u in out["unknown"]], [other])
		self.assertEqual([(s["path"], s["recorded"]) for s in out["stray"]], [(found[1]["path"], path)])
		page = reconcile.live_page("", 1000, add_to_date(now_datetime(), seconds=5).isoformat())
		self.assertIn({"key": key, "path": path}, page["items"])
		h = holds.acquire("migration", 60, wait=0)["hold"]
		self.assertTrue(reconcile.check(found, started)["held"])
		self.assertTrue(reconcile.mark_missing([key], started)["held"])
		holds.release(h)
		self.assertTrue(
			reconcile.check(found, started)["held"], "a scan begun before a migration stands down"
		)

	def test_quarantine_expiry_never_purges_a_possible_only_copy(self):
		from cloudy_core.storage import reconcile

		intent, _ = self.stored()
		gone = str(uuid.uuid7())
		out = reconcile.quarantine_check(
			[{"key": intent["object_key"], "kind": "integrity"}, {"key": gone, "kind": "orphans"}]
		)
		self.assertEqual(out["actions"], ["report", "purge"])
		self.assertGreaterEqual(out["retention_days"], 1)


class TestServiceAuthentication(StorageCase):
	def request(self, route="internal/transfer/check", body=b"{}", ts=None, secret=None, tamper=False):
		ts = int(time.time()) if ts is None else ts
		msg = f"{ts}\nPOST\n{route}\n{hashlib.sha256(body).hexdigest()}".encode()
		mac = hmac.new(secret or self.secret, msg, hashlib.sha256).hexdigest()
		headers = {
			"X-Cloudy-Service": f"v1:{ts}:{mac}",
			"X-Cloudy-Api-Route": "internal/other" if tamper else route,
		}
		return SimpleNamespace(headers=headers, get_data=lambda cache=True: body)

	def test_valid_signature_accepted(self):
		signing.verify_service_request(self.request())

	def test_forged_stale_or_replayed_elsewhere_refused(self):
		for request in (
			self.request(secret=b"x" * 32),
			self.request(ts=int(time.time()) - 600),
			self.request(tamper=True),
		):
			with self.assertRaises(ApiError) as e:
				signing.verify_service_request(request)
			self.assertEqual(e.exception.status, 401)

	def test_internal_routes_refuse_user_sessions(self):
		frappe.db.commit()  # refused requests roll back their transaction
		status_code, body = call(
			"POST", "internal/transfer/check", {"upload_id": str(uuid.uuid4())}, as_user=self.user
		)
		self.assertEqual((status_code, body["code"]), (401, "service_authentication_required"))
		admin = make_user("admin", admin=True)
		status_code, _ = call("POST", "internal/storage/gc/claim", {"limit": 1}, as_user=admin)
		self.assertEqual(status_code, 401)

	def test_internal_routes_are_not_in_the_public_description(self):
		from cloudy_core.api.openapi import build

		self.assertFalse([p for p in build()["paths"] if p.startswith("/internal")])


class TestAdminTwoFactor(StorageCase):
	def test_admin_api_requires_enrolled_two_factor(self):
		admin = make_user("admin", admin=True, two_factor=False)
		frappe.db.commit()  # the refused request rolls back its transaction
		status_code, body = call("GET", "admin/storage", as_user=admin)
		self.assertEqual((status_code, body["code"]), (403, "two_factor_required"))
		from cloudy_core.identity import twofactor

		twofactor._set_flag(admin, True)
		status_code, body = call("GET", "admin/storage", as_user=admin)
		self.assertEqual(status_code, 200)
		self.assertTrue(body["volume"]["writable"])


class TestMediaProcessing(StorageCase):
	"""The cloudy-media worker protocol: leases, attempts, validated results, derived links."""

	def stored(self, content_type="image/jpeg", sha=SHA):
		up = self.ticket(sha=sha, content_type=content_type)
		intent, _ = self.finish(up["upload_id"], sha=sha)
		return intent["blob_id"]

	def claim_mine(self, blob):
		# As a current worker would claim (contract and tasks; storage/workers.py).
		from cloudy_core.storage.workers import CONTRACTS

		contract = CONTRACTS["media"]["contract"]
		jobs = media.claim(20, "test", contract=contract, tasks=["derive", "play", "motion", "doc"])
		return [j for j in jobs if j["job"] == blob]

	def test_photos_and_videos_are_queued_once_other_files_never(self):
		blob = self.stored()
		self.assertEqual(
			frappe.db.get_value("Cloudy Media Item", blob, ["kind", "state"]), ("image", "pending")
		)
		self.assertFalse(frappe.db.exists("Cloudy Media Item", self.stored("application/pdf", "cd" * 32)))
		video = self.stored("video/mp4", "ef" * 32)
		self.assertEqual(frappe.db.get_value("Cloudy Media Item", video, "kind"), "video")

	def test_lease_attempts_and_failures(self):
		blob = self.stored()
		self.assertEqual(len(self.claim_mine(blob)), 1)
		self.assertEqual(self.claim_mine(blob), [], "leased jobs are not handed out twice")
		frappe.db.set_value(
			"Cloudy Media Item", blob, "leased_until", add_to_date(now_datetime(), minutes=-1)
		)
		self.assertEqual(len(self.claim_mine(blob)), 1, "an expired lease (crashed worker) is reclaimed")
		media.failed(blob, "timeout", permanent=False)
		self.assertEqual(frappe.db.get_value("Cloudy Media Item", blob, "state"), "pending")
		self.assertEqual(len(self.claim_mine(blob)), 1)
		media.failed(blob, "timeout", permanent=False)  # third attempt used up
		self.assertEqual(frappe.db.get_value("Cloudy Media Item", blob, ["state", "attempts"]), ("failed", 3))
		self.assertEqual(self.claim_mine(blob), [])
		other = self.stored(sha="12" * 32)
		self.claim_mine(other)
		media.failed(other, "not an image", permanent=True)
		self.assertEqual(frappe.db.get_value("Cloudy Media Item", other, "state"), "failed")

	def test_recolour_refresh_is_queued_claimed_released_and_never_lost(self):
		"""D-181: only photos with another colour profile are queued; only contract-11 workers get the job; a
		refused job waits again, a failed one is retried, and after the last attempt the photo keeps its
		earlier previews."""
		from cloudy_core.storage.workers import CONTRACTS

		blob = self.stored()
		srgb = self.stored(sha="34" * 32)
		for name, profile in ((blob, "Display P3"), (srgb, "sRGB IEC61966-2.1")):
			frappe.db.set_value(
				"Cloudy Media Item",
				name,
				{
					"state": "ready",
					"variants": "thumb,preview,tile",
					"tile": "ready",
					"exif": json.dumps({"color_profile": profile}),
				},
			)
		plan = media.queue_recolour(items=[blob, srgb])
		self.assertEqual((plan["candidates"], plan["queued"], plan["profiles"]), (1, 0, [["Display P3", 1]]))
		self.assertEqual(media.queue_recolour(items=[blob, srgb], dry_run=False)["queued"], 1)
		self.assertEqual(frappe.db.get_value("Cloudy Media Item", srgb, "tile"), "ready")

		def claim(contract):
			jobs = media.claim(
				1, "test", lane="derive", contract=contract, tasks=list(CONTRACTS["media"]["tasks"])
			)
			return [j for j in jobs if j["job"] == blob]

		self.assertEqual(claim(10), [], "a contract-10 worker is not given the refresh")
		job = claim(11)
		self.assertEqual((job[0]["task"], job[0]["contract"]), ("recolour", 11))
		self.assertEqual(
			frappe.db.get_value("Cloudy Media Item", blob, ["tile", "state"]), ("recolouring", "ready")
		)
		media.release(blob, "recolour")
		self.assertEqual(
			frappe.db.get_value("Cloudy Media Item", blob, ["tile", "tile_attempts"]), ("recolour", 0)
		)
		for _ in range(2):
			claim(11)
			media.failed(blob, "timeout", permanent=False, task="recolour")
			self.assertEqual(frappe.db.get_value("Cloudy Media Item", blob, "tile"), "recolour")
		claim(11)
		media.failed(blob, "timeout", permanent=False, task="recolour")
		self.assertEqual(
			frappe.db.get_value("Cloudy Media Item", blob, ["tile", "variants"]),
			("ready", "thumb,preview,tile"),
		)
		media.queue_recolour(items=[blob], dry_run=False)
		claim(11)
		media.recolour_done(blob, "aGFzaA==")
		self.assertEqual(
			frappe.db.get_value("Cloudy Media Item", blob, ["tile", "thumbhash"]), ("ready", "aGFzaA==")
		)

	def test_conversion_leases_follow_the_worker_contract_and_its_heartbeat(self):
		def queued(sha):
			video = self.stored("video/mp4", sha)
			frappe.db.set_value(
				"Cloudy Media Item", video, {"state": "ready", "playback": "pending", "duration": 600}
			)
			return video

		def lease_minutes(video):
			until = frappe.db.get_value("Cloudy Media Item", video, "play_leased_until")
			return round((until - now_datetime()).total_seconds() / 60)

		def claim(contract):
			return [
				j["job"]
				for j in media.claim(1, "test", lane="play", contract=contract, tasks=["play", "motion"])
				if j["task"] == "play"
			]

		old = queued("a1" * 32)
		self.assertEqual(claim(7), [old])
		self.assertEqual(lease_minutes(old), media.play_lease_minutes(600), "contract 7: long fixed lease")
		self.assertFalse(media.extend(old, "derive"), "only conversions are extended")
		new = queued("a2" * 32)
		self.assertEqual(claim(8), [new])
		self.assertEqual(
			lease_minutes(new), media.HEARTBEAT_LEASE_MINUTES, "contract 8: short, extended lease"
		)
		frappe.db.set_value(
			"Cloudy Media Item", new, "play_leased_until", add_to_date(now_datetime(), minutes=2)
		)
		self.assertTrue(media.extend(new, "play"))
		self.assertEqual(lease_minutes(new), media.HEARTBEAT_LEASE_MINUTES)
		# A lease that ran out may belong to another worker now: never extended.
		frappe.db.set_value(
			"Cloudy Media Item", new, "play_leased_until", add_to_date(now_datetime(), minutes=-1)
		)
		self.assertFalse(media.extend(new, "play"))
		media.play_done(new)
		self.assertFalse(media.extend(new, "play"), "a finished conversion is not extended")

	def test_results_are_validated_and_late_results_ignored(self):
		blob = self.stored()
		media.done(blob, {"width": 10, "height": 10, "variants": ["thumb"]})  # not leased: ignored
		self.assertEqual(frappe.db.get_value("Cloudy Media Item", blob, "state"), "pending")
		self.claim_mine(blob)
		media.done(
			blob,
			{
				"width": 4000,
				"height": -5,
				"taken_at": "2024-06-01T12:34:56+02:00",
				"taken_offset": "+02:00; drop table",
				"latitude": 123.0,
				"longitude": 6.0,
				"phash": "zz" * 8,
				"camera_model": "x" * 500,
				"variants": ["thumb", "preview", "../../objects"],
			},
		)
		m = media.item(blob)
		self.assertEqual((m.state, m.width, m.height), ("ready", 4000, 0))
		self.assertEqual((m.latitude, m.longitude, m.phash, m.taken_offset), (0, 0, None, None))
		self.assertEqual(len(m.camera_model), 80)
		self.assertEqual(m.variants, "thumb,preview")
		self.assertEqual(to_iso(m.taken_at)[:19], to_iso(to_system("2024-06-01T10:34:56Z"))[:19])

	def test_derived_links_are_stable_per_bucket_and_bound_to_their_reference(self):
		blob = self.stored()
		ref = frappe.db.get_value("Cloudy Object Ref", {"blob": blob}, "name")
		self.claim_mine(blob)
		media.done(blob, {"width": 1, "height": 1, "variants": ["thumb", "preview"]})
		m = media.item(blob)
		first = media.links(self.user, m, ref)
		self.assertEqual(set(first), {"thumb", "preview"})
		self.assertEqual(first, media.links(self.user, m, ref), "browsers can cache them")
		payload = json.loads(b64url_decode(first["thumb"].rsplit("/", 1)[1].split(".")[1]))
		self.assertEqual(
			(payload["typ"], payload["ref"], payload["key"], payload["var"]),
			("derived", ref, m.object_key, "thumb"),
		)
		self.assertGreater(payload["exp"], time.time() + media.LINK_BUCKET - 1)
		self.assertEqual(media.links_for_refs(self.user, [ref]), {ref: first})
		engine.check_access(ref, m.object_key, self.user, "", 1)
		engine.drop_ref(self.user, ref)
		with self.assertRaises(ApiError):
			engine.check_access(ref, m.object_key, self.user, "", 1)  # deleted: its links end
		self.assertEqual(media.links(self.user, None, ref), {})

	def test_batched_access_checks_answer_per_item(self):
		from cloudy_core.api import storage as api

		blob = self.stored()
		ref = frappe.db.get_value("Cloudy Object Ref", {"blob": blob}, "name")
		key = frappe.db.get_value("Cloudy Blob", blob, "object_key")
		item = {"ref_id": ref, "object_key": key, "user": self.user, "epoch": 1}
		items = [
			item,
			{**item, "ref_id": str(uuid.uuid4())},
			{**item, "user": "nobody@cloudy-test.example"},
			item,
		]
		out = api.i_access_many(SimpleNamespace(body={"items": items}))
		self.assertEqual(
			[r["status"] for r in out["results"]], [200, 404, 404, 200], "a refusal answers for its own item"
		)
		engine.drop_ref(self.user, ref)
		out = api.i_access_many(SimpleNamespace(body={"items": [item]}))
		self.assertEqual(out["results"], [{"status": 404, "code": "not_found"}], "deleted: its links end")

	def test_link_session_tags(self):
		self.assertEqual(engine.session_tag(None), "")
		self.assertEqual(engine.session_tag("Guest"), "")
		tag = engine.session_tag("abc")
		self.assertEqual(len(tag), 32)
		self.assertEqual(tag, engine.session_tag("abc"))
		self.assertNotEqual(tag, engine.session_tag("abd"))
		self.assertNotIn("abc", tag)

	def test_purged_blobs_forget_their_media(self):
		blob = self.stored()
		media.forget([blob])
		self.assertFalse(frappe.db.exists("Cloudy Media Item", blob))

	def test_worker_routes_refuse_user_sessions(self):
		frappe.db.commit()
		status_code, _ = call("POST", "internal/media/claim", {"limit": 1, "worker": "x"}, as_user=self.user)
		self.assertEqual(status_code, 401)
