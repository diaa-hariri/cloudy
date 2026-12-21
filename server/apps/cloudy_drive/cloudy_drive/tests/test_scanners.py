"""Integrated scanners (D-178): configuration, credentials, worker sync, tasks and uploads into Drive.
Synthetic accounts and addresses only."""

import hashlib
import json
import uuid

import frappe
from cloudy_core import audit, scanners
from cloudy_core.api.router import ApiError
from cloudy_core.tests import test_storage
from cloudy_core.tests.utils import purge_test_app_data

from cloudy_drive import drive

DEVICE = "00000000-0000-4000-8000-00000000abcd"


class TestScanners(test_storage.StorageCase):
	def setUp(self):
		super().setUp()
		scanners.ensure_tables()
		frappe.db.sql(f"delete from `{scanners.TABLE}`")
		frappe.db.sql(f"delete from `{scanners.TASKS}`")
		scanners.mark_worker_seen(False)  # no worker until a test syncs
		self.was_on = scanners.integration_enabled()
		scanners.set_integration("Administrator", True)

	def tearDown(self):
		frappe.db.sql(f"delete from `{scanners.TABLE}`")
		frappe.db.sql(f"delete from `{scanners.TASKS}`")
		scanners.set_integration("Administrator", self.was_on)
		purge_test_app_data()
		super().tearDown()

	def scanner(self, **extra):
		return scanners.create(
			"Administrator",
			{
				"address": "192.168.50.20",
				"device_uuid": DEVICE,
				"make_model": "Synthetic MFP",
				"account": self.user,
				**extra,
			},
		)

	def token(self, scanner_id):
		return next(s["token"] for s in scanners.sync({})["scanners"] if s["id"] == scanner_id)

	def test_addresses_and_networks_must_be_private_and_small(self):
		self.assertEqual(scanners.clean_address("192.168.1.20"), "http://192.168.1.20")
		self.assertEqual(scanners.clean_address("https://scanner.lan:8443/"), "https://scanner.lan:8443")
		for bad in (
			"8.8.8.8",
			"127.0.0.1",
			"http://[::1]",
			"ftp://10.0.0.1",
			"localhost",
			"10.0.0.1:99999",
			"169.254.169.254",
			"http://169.254.1.20",
			"http://[fd00:ec2::254]",
			"http://[::ffff:169.254.169.254]",
			"http://[::ffff:8.8.8.8]",
			"http://[::ffff:127.0.0.1]",
		):
			with self.assertRaises(ApiError, msg=bad):
				scanners.clean_address(bad)
		self.assertEqual(scanners.clean_network("192.168.1.7/24"), "192.168.1.0/24")
		for bad in ("192.168.0.0/16", "8.8.8.0/24", "fd00::/120", "nonsense"):
			with self.assertRaises(ApiError, msg=bad):
				scanners.clean_network(bad)

	def test_a_scanner_is_set_up_and_its_credential_never_shown(self):
		created = self.scanner(
			label="Office", folder="Documents/Scans", resolution=200, ocr_languages="fra+ara"
		)
		self.assertEqual(
			(created["label"], created["folder"], created["resolution"]), ("Office", "Documents/Scans", 200)
		)
		listed = json.dumps(scanners.list_scanners(), default=str)
		self.assertNotIn("cs1_", listed)
		self.assertNotIn("token", listed)
		stored = frappe.db.sql(f"select token_secret, token_hash from `{scanners.TABLE}`", as_dict=True)[0]
		self.assertNotIn("cs1_", stored.token_secret)  # encrypted at rest
		token = self.token(created["id"])
		self.assertTrue(token.startswith("cs1_"))
		self.assertEqual(hashlib.sha256(token.encode()).hexdigest(), stored.token_hash)
		with self.assertRaises(ApiError):  # one setup per device
			self.scanner()
		with self.assertRaises(ApiError):
			scanners.create(
				"Administrator", {"address": "192.168.50.21", "device_uuid": "x", "account": self.user}
			)
		with self.assertRaises(ApiError):
			scanners.update("Administrator", created["id"], {"ocr_languages": "klingon"})

	def test_the_credential_uploads_only_into_its_destination_and_stops_when_revoked(self):
		created = self.scanner(folder="Scans")
		token = self.token(created["id"])
		scanner = scanners.scanner_for_token(token)
		sha = hashlib.sha256(uuid.uuid4().bytes).hexdigest()
		ticket = scanners.start_upload(
			scanner,
			{
				"name": "Scan 2026-12-18 14-05-00.pdf",
				"size": 2048,
				"sha256": sha,
				"pages": 2,
				"ocr": "on-device",
			},
		)
		self.assertEqual(ticket["status"], "ticketed")
		up = frappe.get_doc("Drive Upload", ticket["upload_id"])
		folder = drive.node(up.parent_node)
		self.assertEqual((folder.title, folder.parent_node), ("Scans", drive.root_of(self.user).name))
		self.assertEqual(
			json.loads(up.source),
			{"v": 1, "kind": "printer-escl", "client": "cloudy-scanner", "pages": 2, "ocr": "on-device"},
		)
		self.assertEqual(scanners.upload_result(scanner, ticket["upload_id"])["node"], None)
		with self.assertRaises(ApiError):  # someone else's upload is not visible with this credential
			scanners.upload_result(scanner, str(uuid.uuid4()))
		# A second scan finds the same folder; "off" naming is carried to Drive.
		scanners.update("Administrator", created["id"], {"naming": "off"})
		again = scanners.start_upload(
			scanners.scanner_for_token(token),
			{"name": "Scan b.pdf", "size": 10, "sha256": hashlib.sha256(b"b").hexdigest()},
		)
		up2 = frappe.get_doc("Drive Upload", again["upload_id"])
		self.assertEqual(up2.parent_node, folder.name)
		self.assertEqual(json.loads(up2.source)["naming"], "off")
		scanners.set_state("Administrator", created["id"], "disable")
		with self.assertRaises(ApiError):
			scanners.start_upload(
				scanners.scanner_for_token(token), {"name": "c.pdf", "size": 1, "sha256": sha}
			)
		scanners.set_state("Administrator", created["id"], "enable")
		scanners.rotate_credential("Administrator", created["id"])
		with self.assertRaises(ApiError):
			scanners.scanner_for_token(token)
		fresh = self.token(created["id"])
		self.assertNotEqual(fresh, token)
		scanners.remove("Administrator", created["id"])
		with self.assertRaises(ApiError):
			scanners.scanner_for_token(fresh)
		for bad in (None, "", "Bearer x", "cs1_" + "a" * 40):
			with self.assertRaises(ApiError):
				scanners.scanner_for_token(bad)

	def test_the_integration_is_off_until_turned_on_and_off_hands_out_nothing(self):
		created = self.scanner()
		scanners.sync({"version": "1.1.0", "ocr_age": 3})
		task = scanners.start_task("probe", {"address": "192.168.50.21"})
		audit.flush()
		before = frappe.db.count("Cloudy Audit Event", {"event": "scanner.integration_disabled"})
		off = scanners.set_integration("Administrator", False)
		self.assertFalse(off["enabled"])
		self.assertEqual(off["changed_by"], "Administrator")
		self.assertEqual(
			scanners.task(task["id"])["state"], "failed", "waiting tasks end when it is turned off"
		)
		out = scanners.sync(
			{
				"version": "1.1.0",
				"ocr_age": 3,
				"reports": [{"id": created["id"], "status": {"scanner": "Idle"}}],
			}
		)
		self.assertEqual(
			(out["enabled"], out["scanners"], out["tasks"]), (False, [], []), "no scanner or credential"
		)
		self.assertEqual(out["sync_seconds"], scanners.SYNC_IDLE)
		self.assertIsNone(scanners.list_scanners()["scanners"][0]["status"], "reports are ignored while off")
		with self.assertRaises(ApiError) as e:
			scanners.start_task("discover", {"network": "192.168.50.0/24"})
		self.assertEqual(e.exception.code, "scanner_integration_off")
		audit.flush()  # the audit queue is written at the end of each request
		self.assertEqual(
			frappe.db.count("Cloudy Audit Event", {"event": "scanner.integration_disabled"}), before + 1
		)
		scanners.set_integration("Administrator", False)  # unchanged: not audited again
		audit.flush()
		self.assertEqual(
			frappe.db.count("Cloudy Audit Event", {"event": "scanner.integration_disabled"}), before + 1
		)
		service = scanners.list_scanners()["service"]
		self.assertEqual(
			(service["worker"]["online"], service["worker"]["version"], service["ocr"]["online"]),
			(True, "1.1.0", True),
		)
		scanners.set_integration("Administrator", True)
		out = scanners.sync({})
		self.assertEqual((out["enabled"], [s["id"] for s in out["scanners"]]), (True, [created["id"]]))
		self.assertEqual(out["sync_seconds"], scanners.SYNC_ACTIVE)
		scanners.sync({})  # no OCR heartbeat in this report: the OCR service is shown as not running
		self.assertFalse(scanners.list_scanners()["service"]["ocr"]["online"])

	def test_pause_tasks_and_status_through_the_worker_sync(self):
		created = self.scanner()
		with self.assertRaises(ApiError):  # no worker yet
			scanners.start_task("discover", {"network": "192.168.50.0/24"})
		scanners.sync(
			{
				"reports": [
					{
						"id": created["id"],
						"status": {"scanner": "Idle", "feeder": "ScannerAdfEmpty", "x" * 100: "y" * 1000},
					}
				]
			}
		)
		view = scanners.list_scanners()["scanners"][0]
		self.assertTrue(view["worker_online"])
		self.assertEqual(view["status"]["scanner"], "Idle")
		self.assertTrue(all(len(k) <= 40 and len(str(v)) <= 300 for k, v in view["status"].items()))
		task = scanners.start_task("discover", {"network": "192.168.50.9/24"})
		out = scanners.sync({})
		self.assertEqual(
			[(t["kind"], t["args"]) for t in out["tasks"]], [("discover", {"network": "192.168.50.0/24"})]
		)
		self.assertEqual(scanners.sync({})["tasks"], [], "a task is handed out once")
		scanners.sync(
			{
				"results": [
					{
						"task": task["id"],
						"ok": True,
						"result": {"found": [{"address": "http://192.168.50.20", "uuid": DEVICE}]},
					}
				]
			}
		)
		done = scanners.task(task["id"])
		self.assertEqual((done["state"], done["result"]["found"][0]["uuid"]), ("done", DEVICE))
		paused = scanners.set_state("Administrator", created["id"], "pause", 30)
		self.assertEqual(paused["state"], "paused")
		self.assertEqual(next(s for s in scanners.sync({})["scanners"])["state"], "paused")
		frappe.db.sql(f"update `{scanners.TABLE}` set paused_until = now() - interval 1 minute")
		self.assertEqual(
			next(s for s in scanners.sync({})["scanners"])["state"], "active", "a timed pause ends by itself"
		)
		with self.assertRaises(ApiError):
			scanners.set_state("Administrator", created["id"], "pause", 0 - 5)

	def test_separation_is_off_by_default_and_reaches_the_worker_when_turned_on(self):
		"""Separator sheets (D-200): a setting per scanner, off for existing and new scanners, audited."""
		created = self.scanner()
		self.assertFalse(created["separation"])
		self.assertFalse(next(s for s in scanners.sync({})["scanners"])["separation"])
		with self.assertRaises(ApiError):
			scanners.update("Administrator", created["id"], {"separation": "yes"})
		on = scanners.update("Administrator", created["id"], {"separation": True})
		self.assertTrue(on["separation"])
		self.assertTrue(next(s for s in scanners.sync({})["scanners"])["separation"])
		self.assertEqual(
			(on["naming"], on["folder"], on["account"]),
			(created["naming"], created["folder"], created["account"]),
		)
		self.assertFalse(scanners.update("Administrator", created["id"], {"separation": False})["separation"])
		queued = getattr(frappe.local, "cloudy_audit_queue", None) or []
		self.assertTrue(
			any(e["event"] == "scanner.updated" and "separation" in (e["details"] or "") for e in queued)
		)

	def test_a_feed_of_separators_only_is_filed_whole_on_request(self):
		created = self.scanner()
		scanners.sync({})  # the worker is online
		for bad in ("", "../x", "20261221-100000-ABCDEF", "x" * 40):
			with self.assertRaises(ApiError):
				scanners.start_task("file_whole", {"batch": bad}, created["id"])
		task = scanners.start_task("file_whole", {"batch": "20261221-100000-abc123"}, created["id"])
		self.assertEqual(
			[(t["kind"], t["scanner"], t["args"]) for t in scanners.sync({})["tasks"]],
			[("file_whole", created["id"], {"batch": "20261221-100000-abc123"})],
		)
		self.assertEqual(scanners.task(task["id"])["state"], "running")

	def test_manual_duplex_is_off_by_default_validated_and_reaches_the_worker(self):
		"""Manual duplex (D-202): off for new scanners, calibration and wait validated, a settings fingerprint the
		worker compares between the two passes, audited."""
		created = self.scanner()
		self.assertEqual(
			(created["duplex"], created["duplex_order"], created["duplex_rotation"], created["duplex_wait"]),
			(False, "reversed", 0, 120),
		)
		sent = next(s for s in scanners.sync({})["scanners"])
		self.assertFalse(sent["duplex"])
		rev = sent["config_rev"]
		self.assertRegex(rev, r"^[0-9a-f]{16}$")
		self.assertNotIn(created["account"], rev)
		for bad in ({"duplex": "yes"}, {"duplex_order": "random"}, {"duplex_rotation": 90}, {"duplex_wait": 10},
		            {"duplex_wait": 601}, {"duplex_wait": True}):  # fmt: skip
			with self.assertRaises(ApiError):
				scanners.update("Administrator", created["id"], bad)
		on = scanners.update("Administrator", created["id"], {"duplex": True, "duplex_wait": 60})
		self.assertEqual(
			(on["duplex"], on["duplex_wait"], on["separation"]), (True, 60, created["separation"])
		)
		sent = next(s for s in scanners.sync({})["scanners"])
		self.assertEqual(
			(sent["duplex"], sent["duplex_order"], sent["duplex_rotation"], sent["duplex_wait"]),
			(True, "reversed", 0, 60),
		)
		self.assertEqual(sent["config_rev"], rev, "the waiting time is not part of what a scan is filed with")
		scanners.update("Administrator", created["id"], {"duplex_rotation": 180})
		self.assertNotEqual(next(s for s in scanners.sync({})["scanners"])["config_rev"], rev)
		scanners.update("Administrator", created["id"], {"folder": "Elsewhere"})
		self.assertNotEqual(next(s for s in scanners.sync({})["scanners"])["config_rev"], rev)
		queued = getattr(frappe.local, "cloudy_audit_queue", None) or []
		self.assertTrue(
			any(e["event"] == "scanner.updated" and "duplex" in (e["details"] or "") for e in queued)
		)

	def test_duplex_session_decisions_are_validated_tasks(self):
		created = self.scanner()
		scanners.sync({})
		for bad in ("", "../x", "20261221-100000-ABCDEF"):
			with self.assertRaises(ApiError):
				scanners.start_task("duplex_file", {"session": bad}, created["id"])
		for kind in ("duplex_file", "duplex_merge", "duplex_discard"):
			scanners.start_task(kind, {"session": "20261221-100000-abc123"}, created["id"])
		self.assertEqual(
			sorted(t["kind"] for t in scanners.sync({})["tasks"]),
			["duplex_discard", "duplex_file", "duplex_merge"],
		)
