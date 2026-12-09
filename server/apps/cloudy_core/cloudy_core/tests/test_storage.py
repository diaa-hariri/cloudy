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
from frappe.utils import add_to_date, now_datetime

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

	def ticket(self, user=None, size=1000, sha=None, app="drive", device=None, epoch=1, content_type=None):
		return engine.create_upload(
			user or self.user,
			device,
			epoch,
			app,
			"file.bin",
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
					"other": 0,
					"trash": {"lens": 0, "drive": 0},
					"kinds": {"lens": {"photos": 0, "videos": 0}, "drive": {"documents": 1000, "media": 0}},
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
		engine.pause_gc(60)
		self.assertTrue(engine.gc_claim(10)["paused"])
		engine.resume_gc()
		self.assertFalse(engine.gc_claim(10)["paused"])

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
		jobs = media.claim(20, "test", contract=2, tasks=["derive", "play", "motion", "doc"])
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
