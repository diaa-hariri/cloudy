"""End-to-end transfer tests through the edge (see support.py): tus uploads, downloads, revocation,
quotas, deduplication, and crash/restart drills against the real cloudy-transfer service.

Payloads are synthetic and deterministic (seeded PRNG), generated while streaming, so no test holds
a whole file in memory. Every object created here is deleted again: references through the API,
then the unreferenced Blobs are collected by tearDownModule.
"""

from __future__ import annotations

import hashlib
import os
import random
import threading
import time
import unittest

import frappe
import requests

import support as s
from support import Client, problem

UPLOADS = s.EDGE + "/transfer/uploads/"
INTERNAL = os.environ.get("CLOUDY_TRANSFER_INTERNAL", "http://transfer:8081")
# Crash drills need the host to restart the container (cloudy.sh transfer-check runs a watcher).
DRILLS = os.environ.get("CLOUDY_TRANSFER_DRILLS") == "1"
MiB = 1 << 20
TUS = {"Tus-Resumable": "1.0.0"}


def stream(seed: int, size: int, start: int = 0, stop: int | None = None, pause=None):
	"""Deterministic synthetic bytes [start, stop) of a payload, produced chunk by chunk."""
	rng, pos, stop = random.Random(seed), 0, size if stop is None else stop
	while pos < stop:
		block = rng.randbytes(min(MiB, size - pos))
		lo, hi = max(start - pos, 0), min(stop - pos, len(block))
		if hi > lo:
			yield block[lo:hi]
		pos += len(block)
		if pause:
			pause(pos)


def digest(seed: int, size: int) -> str:
	h = hashlib.sha256()
	for block in stream(seed, size):
		h.update(block)
	return h.hexdigest()


class Upload:
	"""One tus upload driven step by step."""

	def __init__(
		self,
		client: Client,
		size: int,
		seed: int | None = None,
		declare=True,
		app="drive",
		name="synthetic.bin",
		content_type="application/octet-stream",
	):
		self.client, self.size = client, size
		self.seed = random.randrange(1 << 30) if seed is None else seed
		self.sha = digest(self.seed, size)
		self.body = {"app": app, "filename": name, "size": size, "content_type": content_type}
		if declare:
			self.body["sha256"] = self.sha
		self.id = self.token = None

	def ticket(self) -> requests.Response:
		response = self.client.post("/transfer/uploads", self.body)
		if response.status_code == 201:
			self.id, self.ticket_value = response.json()["upload_id"], response.json()["ticket"]
			s.SECRETS_SEEN.add(self.ticket_value)
		return response

	def create(self) -> requests.Response:
		if not self.id:
			assert self.ticket().status_code == 201
		response = requests.post(
			UPLOADS,
			headers={**TUS, "Upload-Length": str(self.size), "Cloudy-Upload-Ticket": self.ticket_value},
			timeout=30,
		)
		if response.status_code == 201:
			self.token = response.headers["Cloudy-Upload-Token"]
			s.SECRETS_SEEN.add(self.token)
		return response

	def headers(self, **extra) -> dict:
		return {**TUS, "Cloudy-Upload-Token": self.token, **extra}

	def patch(self, start=0, stop=None, pause=None, timeout=600) -> requests.Response:
		return requests.patch(
			UPLOADS + self.id,
			data=stream(self.seed, self.size, start, stop, pause),
			timeout=timeout,
			headers=self.headers(
				**{"Content-Type": "application/offset+octet-stream", "Upload-Offset": str(start)}
			),
		)

	def head(self) -> requests.Response:
		return requests.head(UPLOADS + self.id, headers=self.headers(), timeout=30)

	def offset(self) -> int:
		return int(self.head().headers["Upload-Offset"])

	def run(self) -> requests.Response:
		assert self.create().status_code == 201
		return self.patch()


def wait_for_transfer(timeout=60):
	deadline = time.monotonic() + timeout
	while time.monotonic() < deadline:
		try:
			if requests.get(INTERNAL + "/internal/health", timeout=2).status_code == 200:
				return
		except requests.RequestException:
			pass
		time.sleep(0.5)
	raise AssertionError("transfer service did not come back")


def fault(point: str, upload_id: str = "*"):
	assert (
		requests.post(
			INTERNAL + "/internal/faults", json={"point": point, "upload_id": upload_id}, timeout=5
		).status_code
		== 204
	)


def setUpModule():
	s.connect()


def tearDownModule():
	s.write_secrets_for_log_scan()
	s.cleanup()
	frappe.destroy()


class Base(unittest.TestCase):
	def setUp(self):
		s.fresh()
		s.reset_limits()
		self.address = s.make_user("xfer")
		self.client = Client()
		self.assertEqual(self.client.login(self.address).status_code, 200)

	def download(self, ref_id, client=None, **body) -> str:
		response = (client or self.client).post(f"/storage/refs/{ref_id}/download", body)
		self.assertEqual(response.status_code, 200, response.text)
		url = response.json()["url"]
		s.SECRETS_SEEN.add(url.rsplit("/", 1)[1])
		return s.EDGE + url

	def assert_stored(self, upload: Upload, ref_id: str):
		"""Download the whole object (streamed) and compare its SHA-256."""
		h = hashlib.sha256()
		with requests.get(self.download(ref_id), stream=True, timeout=600) as response:
			self.assertEqual(response.status_code, 200)
			for block in response.iter_content(MiB):
				h.update(block)
		self.assertEqual(h.hexdigest(), upload.sha)


class TestUploads(Base):
	def test_sizes_are_stored_exactly(self):
		for size in (1, 4096, MiB + 7, 24 * MiB):
			with self.subTest(size=size):
				upload = Upload(self.client, size)
				response = upload.run()
				self.assertEqual(response.status_code, 201, response.text)
				self.assertEqual(response.headers["Cloudy-Blob-Sha256"], upload.sha)
				self.assert_stored(upload, response.headers["Cloudy-Ref-Id"])
		usage = self.client.get("/storage/usage").json()
		self.assertEqual(usage["used_bytes"], 1 + 4096 + MiB + 7 + 24 * MiB)
		self.assertEqual(usage["reserved_bytes"], 0)
		split = usage["by_app"]
		self.assertNotIn("unavailable", split)
		self.assertEqual(split["lens"] + split["drive"] + split["other"], usage["used_bytes"])

	def test_storage_split_never_fails_the_storage_answer(self):
		"""D-166: the iPhone app (build 92) cannot decode a storage answer without a complete `by_app`, and
		treats a failed answer as an unreachable server. A split that fails gives the last one computed,
		else the shape with no figures."""
		from unittest import mock

		from cloudy_core.storage import engine

		key = f"cloudy:usage-by-app:{self.address}"
		frappe.cache.delete_value(key)
		shape = {"lens", "drive", "other", "trash", "kinds"}
		with mock.patch.object(engine, "usage_by_app", side_effect=RuntimeError("synthetic")):
			split = engine.cached_usage_by_app(self.address)
		self.assertTrue(split["unavailable"])
		self.assertLessEqual(shape, set(split))
		self.assertEqual(set(split["kinds"]["lens"]), {"photos", "videos"})
		exact = engine.usage_by_app(self.address)
		with mock.patch.object(engine, "usage_by_app", return_value=exact) as computed:
			self.assertEqual(engine.cached_usage_by_app(self.address), exact)
			self.assertEqual(engine.cached_usage_by_app(self.address), exact)
			self.assertEqual(computed.call_count, 1)  # the second answer came from the cache
		cached = frappe.cache.get_value(key)
		frappe.cache.set_value(key, {**cached, "at": cached["at"] - engine.USAGE_CACHE_SECONDS - 1})
		with mock.patch.object(engine, "usage_by_app", side_effect=RuntimeError("synthetic")):
			self.assertEqual(engine.cached_usage_by_app(self.address), exact)  # stale beats none
		frappe.cache.delete_value(key)
		usage = self.client.get("/storage/usage").json()
		self.assertLessEqual(shape, set(usage["by_app"]))
		self.assertIsInstance(usage["used_bytes"], int)

	def test_interrupted_upload_resumes_from_the_server_offset(self):
		upload = Upload(self.client, 40 * MiB, declare=False)
		self.assertEqual(upload.create().status_code, 201)

		class Cut(Exception):
			pass

		def cut(pos):
			if pos >= 20 * MiB:
				raise Cut  # the client drops the connection mid-request

		with self.assertRaises((Cut, requests.ConnectionError)):
			upload.patch(pause=cut)
		offset = upload.offset()
		self.assertGreater(offset, 0)
		self.assertLessEqual(offset, 20 * MiB)
		self.assertEqual(upload.patch(start=offset + 1).status_code, 409)  # wrong offset
		response = upload.patch(start=offset)
		self.assertEqual(response.status_code, 201, response.text)
		self.assertEqual(response.headers["Cloudy-Blob-Sha256"], upload.sha)
		ref = response.headers["Cloudy-Ref-Id"]
		head = upload.head()  # the acknowledgement can be fetched again
		self.assertEqual(head.headers.get("Cloudy-Ref-Id"), ref)
		self.assert_stored(upload, ref)

	def test_tickets_and_session_tokens_are_enforced(self):
		upload = Upload(self.client, 1000)
		upload.ticket()
		for headers in (
			{"Upload-Length": "1000"},
			{"Upload-Length": "1000", "Cloudy-Upload-Ticket": upload.ticket_value[:-6] + "AAAAAA"},
			{"Upload-Length": "1001", "Cloudy-Upload-Ticket": upload.ticket_value},
			{"Upload-Defer-Length": "1", "Cloudy-Upload-Ticket": upload.ticket_value},
		):
			response = requests.post(UPLOADS, headers={**TUS, **headers}, timeout=30)
			self.assertIn(response.status_code, (400, 401, 403), headers)
		self.assertEqual(upload.create().status_code, 201)
		self.assertEqual(
			problem(
				requests.post(
					UPLOADS,
					headers={**TUS, "Upload-Length": "1000", "Cloudy-Upload-Ticket": upload.ticket_value},
					timeout=30,
				)
			)["code"],
			"ticket_used",
		)
		token = upload.token
		upload.token = token[:-4] + "AAAA"
		self.assertEqual(upload.patch().status_code, 401)
		upload.token = None
		self.assertEqual(upload.head().status_code, 401)
		upload.token = token
		self.assertEqual(
			requests.get(UPLOADS + upload.id, headers=upload.headers(), timeout=30).status_code, 405
		)

	def test_expired_ticket_is_refused(self):
		upload = Upload(self.client, 1000)
		upload.ticket()
		frappe.db.set_value("Cloudy Upload Session", upload.id, "ticket_expires_at", "2000-01-01 00:00:00")
		frappe.db.commit()
		self.assertEqual(problem(upload.create())["code"], "ticket_expired")

	def test_checksum_mismatch_keeps_nothing(self):
		upload = Upload(self.client, 2 * MiB, declare=False)
		upload.body["sha256"] = "0" * 64
		response = upload.run()
		self.assertEqual(problem(response)["code"], "checksum_mismatch")
		s.fresh()
		self.assertEqual(frappe.db.get_value("Cloudy Upload Session", upload.id, "state"), "failed")
		self.assertEqual(self.client.get("/storage/usage").json()["reserved_bytes"], 0)
		self.assertEqual(self.client.get("/storage/refs").json()["refs"], [])

	def test_cancellation_releases_the_reservation(self):
		upload = Upload(self.client, 8 * MiB)
		upload.create()
		upload.patch(stop=MiB)
		self.assertEqual(
			requests.delete(UPLOADS + upload.id, headers=upload.headers(), timeout=30).status_code, 204
		)
		self.assertEqual(self.client.get(f"/transfer/uploads/{upload.id}").json()["state"], "cancelled")
		self.assertEqual(self.client.get("/storage/usage").json()["reserved_bytes"], 0)
		other = Upload(self.client, 1000)
		other.ticket()
		self.assertEqual(self.client.call("DELETE", f"/transfer/uploads/{other.id}").status_code, 204)
		self.assertEqual(problem(other.create())["code"], "ticket_used")

	def test_device_revocation_stops_an_upload_in_flight(self):
		upload = Upload(self.client, 64 * MiB)
		upload.create()
		started, release = threading.Event(), threading.Event()

		def pause(pos):
			if pos == 16 * MiB:
				started.set()
				release.wait(30)

		result = {}
		thread = threading.Thread(target=lambda: result.setdefault("r", upload.patch(pause=pause)))
		thread.start()
		self.assertTrue(started.wait(60))
		other = Client()
		self.assertEqual(other.login(self.address).status_code, 200)
		device = next(d for d in self.client.get("/account/devices").json()["devices"] if d["current"])
		self.assertEqual(other.call("DELETE", f"/account/devices/{device['id']}").status_code, 204)
		release.set()
		thread.join(120)
		self.assertEqual(result["r"].status_code, 403, result["r"].text)
		s.fresh()
		self.assertEqual(frappe.db.get_value("Cloudy Upload Session", upload.id, "state"), "revoked")
		self.assertEqual(other.get("/storage/usage").json()["reserved_bytes"], 0)
		self.assertEqual(other.get("/storage/refs").json()["refs"], [])

	def test_concurrent_uploads(self):
		uploads = [Upload(self.client, 6 * MiB + i) for i in range(4)]
		for upload in uploads:
			self.assertEqual(upload.create().status_code, 201)
		results = [None] * len(uploads)
		threads = [
			threading.Thread(target=lambda i=i: results.__setitem__(i, uploads[i].patch()))
			for i in range(len(uploads))
		]
		for thread in threads:
			thread.start()
		for thread in threads:
			thread.join(300)
		self.assertEqual([r.status_code for r in results], [201] * len(uploads))
		self.assertEqual(len(self.client.get("/storage/refs").json()["refs"]), len(uploads))


class TestQuotaAndDeduplication(Base):
	def test_concurrent_reservations_never_exceed_the_quota(self):
		account = frappe.db.get_value("Cloudy Account", {"user": self.address}, "name")
		frappe.db.set_value("Cloudy Account", account, "quota_bytes", 10_000_000)
		s.set_settings(max_parallel_uploads=32)
		try:
			codes = []
			lock = threading.Lock()

			def reserve():
				response = Upload(self.client, 3_000_000, seed=1, declare=False).ticket()
				with lock:
					codes.append(response.status_code)

			threads = [threading.Thread(target=reserve) for _ in range(12)]
			for thread in threads:
				thread.start()
			for thread in threads:
				thread.join(60)
			self.assertEqual(sorted(codes), [201] * 3 + [413] * 9)
			self.assertEqual(self.client.get("/storage/usage").json()["reserved_bytes"], 9_000_000)
		finally:
			s.set_settings(max_parallel_uploads=4)

	def test_quota_counts_stored_bytes(self):
		account = frappe.db.get_value("Cloudy Account", {"user": self.address}, "name")
		frappe.db.set_value("Cloudy Account", account, "quota_bytes", 3 * MiB)
		frappe.db.commit()
		self.assertEqual(Upload(self.client, 2 * MiB).run().status_code, 201)
		self.assertEqual(problem(Upload(self.client, 2 * MiB).ticket())["code"], "quota_exceeded")

	def test_same_owner_deduplicates_other_accounts_do_not(self):
		first = Upload(self.client, 3 * MiB, seed=42)
		ref = first.run().headers["Cloudy-Ref-Id"]
		again = Upload(self.client, 3 * MiB, seed=42).ticket()  # declared hash: no bytes sent at all
		self.assertEqual((again.status_code, again.json()["status"]), (200, "deduplicated"))
		late = Upload(self.client, 3 * MiB, seed=42, declare=False)  # hash known only after upload
		self.assertEqual(late.run().status_code, 201)
		self.assertEqual(self.client.get("/storage/usage").json()["used_bytes"], 3 * MiB)
		other = Client()
		self.assertEqual(other.login(s.make_user("xfer2")).status_code, 200)
		theirs = Upload(other, 3 * MiB, seed=42)
		self.assertEqual(theirs.ticket().status_code, 201)  # never deduplicated across accounts
		self.assertEqual(theirs.create().status_code, 201)
		self.assertEqual(theirs.patch().status_code, 201)
		s.fresh()
		self.assertEqual(frappe.db.count("Cloudy Blob", {"sha256": first.sha, "state": "committed"}), 2)
		self.assertEqual(problem(other.get(f"/storage/refs/{ref}"))["code"], "not_found")

	def test_simultaneous_uploads_of_the_same_bytes_store_one_file(self):
		"""D-167: two uploads of the same bytes whose intents both ran before either committed (the race
		behind duplicate files after a large import). The second commit joins the first file; its
		own copy, never counted, is released for the collector. Core's steps in that exact order."""
		from cloudy_core.storage import engine

		a, b = (Upload(self.client, 2 * MiB, seed=7, declare=False) for _ in range(2))
		for upload in (a, b):
			self.assertEqual(upload.create().status_code, 201)
		intents = [engine.intent(u.id, u.size, a.sha, True) for u in (a, b)]
		self.assertFalse(any(i["dedup"] for i in intents))  # neither saw the other: two pending files
		first = engine.commit(a.id, intents[0]["blob_id"])
		second = engine.commit(b.id, intents[1]["blob_id"])
		self.assertEqual(second["blob_id"], first["blob_id"])
		self.assertEqual(engine.commit(b.id, intents[1]["blob_id"]), second)  # a retried commit: same answer
		s.fresh()
		self.assertEqual(frappe.db.get_value("Cloudy Blob", intents[1]["blob_id"], "state"), "releasing")
		self.assertEqual(frappe.db.count("Cloudy Blob", {"sha256": a.sha, "state": "committed"}), 1)
		refs = self.client.get("/storage/refs").json()["refs"]
		self.assertEqual({r["id"] for r in refs}, {first["ref_id"], second["ref_id"]})
		usage = self.client.get("/storage/usage").json()
		self.assertEqual((usage["used_bytes"], usage["reserved_bytes"]), (2 * MiB, 0))

	def test_files_stored_twice_before_the_fix_are_merged_on_request(self):
		"""D-167: pairs committed twice before the fix. `report` changes nothing; `merge` needs the owner's
		confirmation, keeps the oldest file, moves every reference to it and releases the other copy."""
		from unittest import mock

		from cloudy_core.storage import dedupe, engine

		a, b = (Upload(self.client, MiB, seed=11, declare=False) for _ in range(2))
		for upload in (a, b):
			self.assertEqual(upload.create().status_code, 201)
		intents = [engine.intent(u.id, u.size, a.sha, True) for u in (a, b)]
		engine.commit(a.id, intents[0]["blob_id"])
		with mock.patch.object(engine, "_committed_twin", return_value=None):  # the behaviour before D-167
			engine.commit(b.id, intents[1]["blob_id"])
		s.fresh()
		self.assertEqual(frappe.db.count("Cloudy Blob", {"sha256": a.sha, "state": "committed"}), 2)
		self.assertEqual(self.client.get("/storage/usage").json()["used_bytes"], 2 * MiB)
		found = dedupe.report(self.address)
		self.assertEqual((found["groups"], found["copies"], found["freed_bytes"]), (1, 1, MiB))
		self.assertEqual(
			frappe.db.count("Cloudy Blob", {"sha256": a.sha, "state": "committed"}), 2
		)  # read-only
		with self.assertRaises(frappe.ValidationError):
			dedupe.merge(user=self.address)  # never without the confirmation
		self.assertEqual(
			dedupe.merge(confirm=dedupe.CONFIRM, user=self.address), {"released": 1, "failed": []}
		)
		s.fresh()
		self.assertEqual(frappe.db.get_value("Cloudy Blob", intents[1]["blob_id"], "state"), "releasing")
		self.assertEqual(
			set(frappe.get_all("Cloudy Object Ref", {"user": self.address}, pluck="blob")),
			{intents[0]["blob_id"]},
		)
		self.assertEqual(
			len(self.client.get("/storage/refs").json()["refs"]), 2
		)  # nothing the user sees goes
		self.assertEqual(self.client.get("/storage/usage").json()["used_bytes"], MiB)
		self.assertEqual(dedupe.report(self.address)["groups"], 0)


class TestDownloads(Base):
	def test_ranges_resume_and_seeking(self):
		upload = Upload(self.client, 12 * MiB + 3, name='clip "one".mp4', content_type="video/mp4")
		ref = upload.run().headers["Cloudy-Ref-Id"]
		url = self.download(ref)
		full = b"".join(stream(upload.seed, upload.size))
		for _ in range(2):  # repeated within the link's lifetime
			for lo, hi in ((0, 0), (100, 4095), (5 * MiB, 9 * MiB - 1), (upload.size - 10, upload.size - 1)):
				response = requests.get(url, headers={"Range": f"bytes={lo}-{hi}"}, timeout=60)
				self.assertEqual(response.status_code, 206)
				self.assertEqual(response.content, full[lo : hi + 1])
		head = requests.head(url, timeout=30)
		self.assertEqual(head.headers["Accept-Ranges"], "bytes")
		self.assertEqual(int(head.headers["Content-Length"]), upload.size)
		self.assertEqual(head.headers["Content-Type"], "video/mp4")
		self.assertTrue(head.headers["Content-Disposition"].startswith("inline"))
		self.assertIn("sandbox", head.headers["Content-Security-Policy"])
		self.assertEqual(head.headers["X-Content-Type-Options"], "nosniff")
		resumed = requests.get(
			url, headers={"Range": "bytes=7000000-", "If-Range": head.headers["ETag"]}, timeout=60
		)
		self.assertEqual((resumed.status_code, resumed.content), (206, full[7000000:]))
		self.assertEqual(
			requests.get(url, headers={"Range": f"bytes={upload.size}-"}, timeout=30).status_code, 416
		)
		redirect = self.client.get(f"/storage/refs/{ref}/content")
		self.assertEqual(redirect.status_code, 302)
		self.assertTrue(redirect.headers["Location"].startswith("/transfer/download/"))

	def test_attachment_and_untrusted_types(self):
		upload = Upload(self.client, 2048, name="../../etc/passwd\r\n.html", content_type="text/html")
		ref = upload.run().headers["Cloudy-Ref-Id"]
		head = requests.head(self.download(ref), timeout=30)
		disposition = head.headers["Content-Disposition"]
		self.assertTrue(disposition.startswith("attachment"), disposition)
		self.assertNotIn("/", disposition.split("filename", 1)[1])
		self.assertNotIn("\r", disposition)

	def test_links_stop_working_when_access_ends(self):
		upload = Upload(self.client, 4096)
		ref = upload.run().headers["Cloudy-Ref-Id"]
		url = self.download(ref)
		self.assertEqual(requests.get(url, timeout=30).status_code, 200)
		self.assertIn(requests.get(url[:-8] + "AAAAAAAA", timeout=30).status_code, (403, 404))
		self.assertEqual(
			problem(Client().post(f"/storage/refs/{ref}/download", {}))["code"], "authentication_required"
		)
		stranger = Client()
		self.assertEqual(stranger.login(s.make_user("stranger")).status_code, 200)
		self.assertEqual(problem(stranger.post(f"/storage/refs/{ref}/download", {}))["code"], "not_found")
		self.assertEqual(self.client.call("DELETE", f"/storage/refs/{ref}").status_code, 204)
		time.sleep(6)  # the transfer service caches an authorisation for at most 5 s
		self.assertEqual(requests.get(url, timeout=30).status_code, 404)

	def test_sign_out_revokes_download_links(self):
		upload = Upload(self.client, 4096)
		ref = upload.run().headers["Cloudy-Ref-Id"]
		url = self.download(ref)
		self.assertEqual(
			self.client.post("/account/devices/revoke-all", {"include_current": True}).status_code, 200
		)
		time.sleep(6)
		self.assertEqual(requests.get(url, timeout=30).status_code, 403)


@unittest.skipUnless(DRILLS, "needs cloudy.sh transfer-check (host restarts the transfer container)")
class TestCrashRecovery(Base):
	def finish_after_restart(self, upload: Upload) -> str:
		wait_for_transfer()
		head = upload.head()
		ref = head.headers.get("Cloudy-Ref-Id")
		if not ref:  # acknowledgement not reached: the client repeats the final request
			response = upload.patch(start=int(head.headers["Upload-Offset"]))
			self.assertEqual(response.status_code, 201, response.text)
			ref = response.headers["Cloudy-Ref-Id"]
		return ref

	def test_crash_at_each_finalisation_step(self):
		for point in ("after_verify", "after_intent", "after_place", "after_commit"):
			with self.subTest(point=point):
				upload = Upload(self.client, 5 * MiB + 1, declare=point != "after_place")
				upload.create()
				fault(point, upload.id)
				try:
					response = upload.patch()
					self.assertGreaterEqual(response.status_code, 500)
				except requests.ConnectionError:
					pass
				ref = self.finish_after_restart(upload)
				s.fresh()
				blob = frappe.db.get_value("Cloudy Upload Session", upload.id, "blob")
				self.assertEqual(
					frappe.db.get_value("Cloudy Blob", blob, ["state", "ref_count"]), ("committed", 1)
				)
				self.assertEqual(frappe.db.count("Cloudy Object Ref", {"upload": upload.id}), 1)
				self.assert_stored(upload, ref)

	def test_process_killed_mid_upload(self):
		upload = Upload(self.client, 48 * MiB, declare=False)
		upload.create()

		def kill(pos):
			if pos == 20 * MiB:
				fault("kill_now")

		try:
			upload.patch(pause=kill)
		except requests.ConnectionError:
			pass
		ref = self.finish_after_restart(upload)
		self.assert_stored(upload, ref)

	def test_graceful_restart_between_requests(self):
		upload = Upload(self.client, 16 * MiB)
		upload.create()
		self.assertEqual(upload.patch(stop=8 * MiB).status_code, 204)
		fault("stop_now")
		time.sleep(1)
		ref = self.finish_after_restart(upload)
		self.assert_stored(upload, ref)


def collect_test_objects():
	"""Delete this run's references, let GC quarantine and purge the Blobs (grace bypassed)."""
	s.fresh()
	users = frappe.get_all("User", filters={"name": ["like", f"%@{s.DOMAIN}"]}, pluck="name")
	if not users:
		return
	from cloudy_core.storage import engine

	for ref in frappe.get_all("Cloudy Object Ref", filters={"user": ["in", users]}, fields=["name", "user"]):
		engine.delete_ref(ref.user, ref.name)
	frappe.db.sql(
		"update `tabCloudy Blob` set gc_marked_at = '2000-01-01' where state = 'gc_candidate' and user in %(u)s",
		{"u": users},
	)
	frappe.db.commit()
	requests.post(INTERNAL + "/internal/reconcile", timeout=120)  # quarantine
	for attempt in range(5):  # GC and the media worker update Blobs concurrently: retry deadlocks
		try:
			frappe.db.sql(
				"update `tabCloudy Blob` set quarantined_at = '2000-01-01' where state = 'quarantined' and user in %(u)s",
				{"u": users},
			)
			frappe.db.commit()
			break
		except frappe.QueryDeadlockError:
			frappe.db.rollback()
			time.sleep(0.5 * (attempt + 1))
	requests.post(INTERNAL + "/internal/reconcile", timeout=120)  # purge
	s.fresh()


_cleanup = tearDownModule


def tearDownModule():
	collect_test_objects()
	_cleanup()
