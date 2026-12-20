"""Integrated scanners end to end (D-178, D-183): the scanner worker and OCR service against a synthetic eSCL
scanner (tests/scanner/fake_escl.py) on the scanner network; synthetic accounts, removed afterwards.

Discovery and probe, setup by an administrator, the feeder rules of the Cloudy Scan Bridge (only a fresh load
of an idle scanner, paused and busy scanners left alone), scan to OCR to Drive to the name suggestion, the
test scan, and removal."""

from __future__ import annotations

import time
import unittest

import frappe
import requests
from cloudy_core import scanners
from frappe.utils.password import decrypt

import support as s
from support import Client

FAKE = "http://172.31.243.10"
FAKE_UUID = "4d9c1f0e-0000-4000-8000-0000000c1a0d"
NETWORK = "172.31.243.0/28"


BEFORE = {}


def setUpModule():
	s.connect()
	BEFORE["integration"] = scanners.integration_enabled()  # put back afterwards, whatever it was


def tearDownModule():
	frappe.db.rollback()
	frappe.db.sql(f"delete from `{scanners.TABLE}` where device_uuid = %s", FAKE_UUID)
	scanners.set_integration("Administrator", BEFORE.get("integration", False))
	frappe.db.commit()
	s.cleanup()


def mine(admin, sid: str) -> dict:
	"""The suite's own scanner in the administrators' list (a site may have other scanners set up)."""
	return next(x for x in admin.get("/admin/scanners").json()["scanners"] if x["id"] == sid)


def fake(path: str, method="POST") -> dict:
	"""The synthetic scanner's test controls, reached from the bench container through the scanner network."""
	return requests.request(method, FAKE + path, timeout=5).json()


class TestScanner(unittest.TestCase):
	def wait(self, what, check, timeout=60, step=1.0):
		deadline = time.monotonic() + timeout
		while time.monotonic() < deadline:
			value = check()
			if value:
				return value
			time.sleep(step)
		self.fail(f"timed out: {what}")

	def task(self, admin, response):
		self.assertEqual(response.status_code, 202, response.text)
		tid = response.json()["id"]
		return self.wait(
			"task",
			lambda: (
				(t := admin.get(f"/admin/scanner-tasks/{tid}").json())["state"] in ("done", "failed") and t
			),
			90,
		)

	def test_scans_from_the_feeder_arrive_in_drive_with_a_suggested_name(self):
		admin = Client()
		admin.login(s.make_user("scanadmin", admin=True))
		owner_email = s.make_user("scanowner")
		owner = Client()
		owner.login(owner_email)
		self.wait("scanner worker", lambda: admin.get("/admin/scanners").json()["worker_online"], 60)

		# Off as installed: the worker only sends its heartbeat (with the OCR service's), nothing is scanned or
		# searched. Turned on by an administrator, the worker follows at its next sync.
		admin.call("PUT", "/admin/scanner-integration", {"enabled": False})
		self.assertEqual(owner.call("PUT", "/admin/scanner-integration", {"enabled": True}).status_code, 403)
		off = admin.post("/admin/scanner-tasks/discover", {"network": NETWORK})
		self.assertEqual((off.status_code, off.json()["code"]), (409, "scanner_integration_off"))
		service = self.wait(
			"OCR service heartbeat",
			lambda: (sv := admin.get("/admin/scanners").json()["service"])["ocr"]["online"] and sv,
			60,
		)
		self.assertEqual((service["enabled"], service["worker"]["version"]), (False, "1.1.1"))
		on = admin.call("PUT", "/admin/scanner-integration", {"enabled": True})
		self.assertEqual((on.status_code, on.json()["enabled"]), (200, True), on.text)
		# (the idle worker syncs every 30 s: the discovery below waits for its next sync)

		# Discovery of the network, then the address itself (capabilities and identity).
		found = self.task(admin, admin.post("/admin/scanner-tasks/discover", {"network": NETWORK}))
		self.assertEqual(found["state"], "done", found)
		self.assertIn(FAKE_UUID, [d["uuid"] for d in found["result"]["found"]])
		probe = self.task(admin, admin.post("/admin/scanner-tasks/probe", {"address": FAKE}))["result"]
		self.assertEqual(
			(probe["uuid"], probe["feeder"], probe["make_model"]), (FAKE_UUID, True, "Synthetic Test Scanner")
		)
		self.assertEqual(admin.post("/admin/scanner-tasks/probe", {"address": "8.8.8.8"}).status_code, 400)

		fake("/control/unload")
		created = admin.post(
			"/admin/scanners",
			{"address": FAKE, "device_uuid": probe["uuid"], "make_model": probe["make_model"], "account": owner_email,
			 "folder": "Scans/Office", "resolution": 150, "ocr_languages": "fra+eng", "label": "Test scanner"},
		)  # fmt: skip
		self.assertEqual(created.status_code, 201, created.text)
		scanner = created.json()
		self.assertNotIn("token", created.text)
		self.assertNotIn("cs1_", admin.get("/admin/scanners").text)
		sid = scanner["id"]
		# The worker's credential must never appear in a log: cloudy.sh greps for it after the suite.
		frappe.db.rollback()
		stored = frappe.db.sql(f"select token_secret from `{scanners.TABLE}` where name = %s", sid)[0][0]
		s.SECRETS_SEEN.add(decrypt(stored))
		frappe.db.rollback()  # no snapshot kept open while the worker updates this row
		self.wait(
			"armed",
			lambda: (mine(admin, sid).get("status") or {}).get("armed"),
			30,
		)

		# A busy scanner (copying) is left alone, and stays disarmed until the feeder is empty again.
		started = fake("/control/state", "GET")["started"]
		fake("/control/busy?on=1")
		fake("/control/load?pages=2")
		time.sleep(6)
		fake("/control/busy?on=0")
		time.sleep(4)
		self.assertEqual(fake("/control/state", "GET")["started"], started, "a busy scanner is never used")

		# Feeder emptied, then paper loaded: one scan of two pages, into Drive, read and named.
		fake("/control/unload")
		self.wait(
			"armed again",
			lambda: (mine(admin, sid).get("status") or {}).get("armed"),
			30,
		)
		fake("/control/load?pages=2")
		self.wait("scan started", lambda: fake("/control/state", "GET")["started"] > started, 30)

		def scans_folder():
			root = owner.get("/drive/root").json()["id"]
			first = {i["name"]: i for i in owner.get(f"/drive/nodes/{root}/children").json()["items"]}.get(
				"Scans"
			)
			if not first:
				return None
			second = {
				i["name"]: i for i in owner.get(f"/drive/nodes/{first['id']}/children").json()["items"]
			}.get("Office")
			if not second:
				return None
			files = owner.get(f"/drive/nodes/{second['id']}/children").json()["items"]
			return files or None

		files = self.wait("a PDF in My Drive/Scans/Office", scans_folder, 240, 3)
		self.assertEqual(len(files), 1)
		self.assertRegex(files[0]["name"], r"^Scan \d{4}-\d{2}-\d{2} \d{2}-\d{2}-\d{2}\.pdf$")
		item = self.wait(
			"name suggestion (the text layer from OCR, read by the office worker)",
			lambda: next((x for x in owner.get("/drive/scan-names").json()["suggestions"] if x["id"] == files[0]["id"]), None),
			180, 3,
		)  # fmt: skip
		self.assertIn("Swisscom", item["suggestion"])
		status = self.wait(
			"verified",
			lambda: (
				(st := mine(admin, sid)["status"])
				and st["verified"] >= 1
				and st
			),
			60,
		)
		self.assertEqual((status["pending"], status["hold"]), (0, 0))

		# Paused: paper is left alone. The test scan then scans what is in the feeder on request.
		self.assertEqual(
			admin.post(f"/admin/scanners/{sid}/pause", {"minutes": 10}).json()["state"], "paused"
		)
		started = fake("/control/state", "GET")["started"]
		fake("/control/unload")
		time.sleep(5)
		fake("/control/load?pages=1")
		time.sleep(10)
		self.assertEqual(fake("/control/state", "GET")["started"], started, "a paused scanner is never used")
		self.assertEqual(admin.post(f"/admin/scanners/{sid}/resume", {}).json()["state"], "active")
		test = self.task(admin, admin.post(f"/admin/scanners/{sid}/test", {}))
		self.assertEqual((test["state"], test["result"]["pages"]), ("done", 1), test)

		# Removal revokes the credential; scans already in Drive stay.
		self.assertEqual(admin.call("DELETE", f"/admin/scanners/{sid}").status_code, 200)
		self.assertNotIn(sid, [x["id"] for x in admin.get("/admin/scanners").json()["scanners"]])
		self.assertTrue(scans_folder())
		# An account without administration cannot see or set up scanners.
		self.assertEqual(owner.get("/admin/scanners").status_code, 403)
