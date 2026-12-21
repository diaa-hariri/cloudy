"""Integrated scanners end to end (D-178, D-183): the scanner worker and OCR service against a synthetic eSCL
scanner (tests/scanner/fake_escl.py) on the scanner network; synthetic accounts, removed afterwards.

Discovery and probe, setup by an administrator, the feeder rules of the Cloudy Scan Bridge (only a fresh load
of an idle scanner, paused and busy scanners left alone), scan to OCR to Drive to the name suggestion, the
test scan, and removal."""

from __future__ import annotations

import re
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
		self.assertEqual((service["enabled"], service["worker"]["version"]), (False, "1.3.0"))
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
			lambda: (st := mine(admin, sid)["status"]) and st["verified"] >= 1 and st,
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


# --- separator sheets (D-200) ---------------------------------------------------------------------------------------
# Three synthetic documents for the naming-equivalence acceptance test: an invoice (issuer and date), a letter naming
# a known family member, and notes that Drive's naming does not recognise (the fallback).
INVOICE = [
	{"lines": ["FACTURE", "Swisscom (Suisse) SA", "Date de facture: 05.12.2026", "Total a payer CHF 79.00",
	           "IBAN CH93 0076 2011 6238 5295 7"]},
	{"lines": ["Detail", "Detail des communications", "Abonnement mobile CHF 79.00", "Page 2"]},
]  # fmt: skip
LETTER = [
	{"lines": ["Cabinet dentaire du Lac", "Dr Paul Exemple, medecin-dentiste", "Rue du Rhone 8, 1204 Geneve",
	           "Madame Lea Modele", "Chemin des Fleurs 4, 1206 Geneve", "Geneve, le 03.12.2026",
	           "Confirmation de rendez-vous", "Nous vous confirmons votre rendez-vous du 14.01.2027 a 09:30.",
	           "En cas d'empechement, merci de nous avertir 24 heures a l'avance."]},
]  # fmt: skip
NOTES = [
	{"lines": ["Notes", "pommes, pain, lait", "appeler le garage"]},
	{"lines": ["Jardin", "tomates et basilic", "arroser le soir"]},
]
KNOWN = "Lea Modele"
SHEET = {"sheet": "en"}
# Words printed on the sheet in its three languages: none may reach a document's text layer.
SHEET_WORDS = ("separator", "separateur", "séparateur", "cloudy", "فاصل")


class TestSeparatorSheets(unittest.TestCase):
	wait = TestScanner.wait
	task = TestScanner.task

	def test_separator_sheets_divide_a_feed_into_documents_named_as_if_scanned_one_by_one(self):
		from cloudy_drive import scannames
		from pypdf import PdfReader

		admin = Client()
		admin.login(s.make_user("sepadmin", admin=True))
		owner_email = s.make_user("sepowner")
		owner = Client()
		owner.login(owner_email)
		other = Client()
		other.login(s.make_user("sepother"))
		saved = owner.call("PUT", "/drive/scan-naming", {"mode": "suggest", "known_people": [KNOWN]})
		self.assertEqual(saved.status_code, 200, saved.text)
		self.wait("scanner worker", lambda: admin.get("/admin/scanners").json()["worker_online"], 60)
		self.assertEqual(admin.call("PUT", "/admin/scanner-integration", {"enabled": True}).status_code, 200)

		fake("/control/unload")
		created = admin.post(
			"/admin/scanners",
			{"address": FAKE, "device_uuid": FAKE_UUID, "make_model": "Synthetic Test Scanner", "account": owner_email,
			 "folder": "Scans/Whole", "resolution": 300, "ocr_languages": "fra+eng", "label": "Separator scanner"},
		)  # fmt: skip
		self.assertEqual(created.status_code, 201, created.text)
		scanner = created.json()
		sid = scanner["id"]
		self.assertFalse(scanner["separation"], "off for a new scanner")
		frappe.db.rollback()
		stored = frappe.db.sql(f"select token_secret from `{scanners.TABLE}` where name = %s", sid)[0][0]
		s.SECRETS_SEEN.add(decrypt(stored))
		frappe.db.rollback()

		def status():
			return mine(admin, sid).get("status") or {}

		def synced():
			"""Two worker syncs after a change: the worker has the scanner's new settings."""
			for _ in range(2):
				seen = admin.get("/admin/scanners").json()["service"]["worker"]["seen_at"]
				self.wait("worker sync", lambda: admin.get("/admin/scanners").json()["service"]["worker"]["seen_at"] != seen, 60)

		def folder(path):
			node = owner.get("/drive/root").json()["id"]
			for part in path.split("/"):
				items = {i["name"]: i for i in owner.get(f"/drive/nodes/{node}/children").json()["items"]}
				if part not in items:
					return []
				node = items[part]["id"]
			return sorted(owner.get(f"/drive/nodes/{node}/children").json()["items"], key=lambda i: i["name"])

		def arrived(path, files, before=()):
			"""The new files of `path` once there are `files` of them and nothing is left to file."""
			new = [i for i in folder(path) if i["id"] not in before]
			return new if len(new) >= files and not status().get("pending") else None

		def scan(pages, path, files, outcome=None, timeout=420):
			"""One feed through the feeder, then everything from it filed (and verified) in `path`."""
			self.wait("armed", lambda: status().get("armed"), 60)
			before = {i["id"] for i in folder(path)}
			started = fake("/control/state", "GET")["started"]
			requests.post(FAKE + "/control/feed", json={"pages": pages}, timeout=5).raise_for_status()
			self.wait("scan started", lambda: fake("/control/state", "GET")["started"] > started, 60)
			self.wait("feeder emptied", lambda: fake("/control/state", "GET")["loaded"] == 0, 120)
			new = self.wait(f"{files} file(s) in {path}", lambda: arrived(path, files, before), timeout, 3)
			self.assertEqual(len(new), files, [i["name"] for i in new])
			if outcome:
				self.assertEqual(status()["batches"][0]["outcome"], outcome)
			return new

		def pdf(node):
			link = owner.post(f"/drive/nodes/{node['id']}/download", {})
			self.assertEqual(link.status_code, 200, link.text)
			s.SECRETS_SEEN.add(link.json()["url"].rsplit("/", 1)[-1])
			body = requests.get(s.EDGE + link.json()["url"], timeout=60)
			self.assertEqual(body.status_code, 200)
			import io

			reader = PdfReader(io.BytesIO(body.content))
			return len(reader.pages), "\n".join((p.extract_text() or "") for p in reader.pages).lower()

		def naming(node):
			"""Drive's naming result for a scanned file, once read: state, proposed name, type and fields found."""

			def read():
				frappe.db.rollback()
				r = frappe.db.sql(
					f"select state, suggestion, doc_type, fields from `{scannames.TABLE}` where node = %s", node["id"], as_dict=True
				)  # fmt: skip
				return r and r[0].state != "reading" and r[0]

			r = self.wait(f"naming of {node['name']}", read, 240, 3)
			return (r.state, r.suggestion, r.doc_type, r.fields)

		def clean(node, pages):
			n, text = pdf(node)
			self.assertEqual(n, pages, node["name"])
			self.assertFalse([w for w in SHEET_WORDS if w in text], f"separator text in {node['name']}")
			return text

		# 1. Off (as installed): a feed with a separator sheet is filed as one PDF, every page kept, as today.
		whole = scan([*INVOICE, SHEET, *LETTER], "Scans/Whole", 1)
		self.assertRegex(whole[0]["name"], r"^Scan \d{4}-\d{2}-\d{2} \d{2}-\d{2}-\d{2}\.pdf$")
		self.assertEqual(pdf(whole[0])[0], 4)
		self.assertEqual(status().get("batches") or [], [], "nothing is read for separators while the setting is off")

		# 2. Turned on: routing, account and naming preference stay as they were.
		on = admin.call("PATCH", f"/admin/scanners/{sid}", {"separation": True, "folder": "Scans/Separate"})
		self.assertEqual(on.status_code, 200, on.text)
		on = on.json()
		self.assertEqual(
			(on["separation"], on["account"], on["naming"], on["resolution"], on["ocr_languages"]),
			(True, owner_email, scanner["naming"], 300, "fra+eng"),
		)
		synced()

		# 3. Naming equivalence, run A: each document scanned on its own (no separator: filed as before).
		run_a = [scan(doc, "Scans/Separate", 1, "none")[0] for doc in (INVOICE, LETTER, NOTES)]
		self.assertTrue(all(re.match(r"^Scan [\d -]+\.pdf$", f["name"]) for f in run_a))

		# 4. Run B: the same three in one feed with separator sheets: three documents, "k of 3", no separator page.
		admin.call("PATCH", f"/admin/scanners/{sid}", {"folder": "Scans/Batch"})
		synced()
		run_b = scan([*INVOICE, SHEET, *LETTER, SHEET, *NOTES], "Scans/Batch", 3, "split")
		for f, k in zip(run_b, (1, 2, 3)):
			self.assertRegex(f["name"], rf"^Scan \d{{4}}-\d{{2}}-\d{{2}} \d{{2}}-\d{{2}}-\d{{2}} - {k} of 3\.pdf$")
		batch = status()["batches"][0]
		self.assertEqual((batch["pages"], batch["parts"], batch["separators"]), (7, 3, 2))
		for a, b, pages in zip(run_a, run_b, (2, 1, 2)):
			self.assertEqual(clean(a, pages), clean(b, pages), "the same text layer")
		results = [(naming(a), naming(b)) for a, b in zip(run_a, run_b)]
		for (a, b), kind in zip(results, ("invoice", "appointment", None)):
			self.assertEqual(a, b, "Drive names a document of a batch exactly as the same document scanned alone")
			self.assertEqual(a[2], kind)
		self.assertIn("Swisscom", results[0][0][1])
		self.assertIn("Lea", results[1][0][1])
		self.assertEqual(results[2][0][0], "none", "the fallback falls back in both runs")
		self.EQUIVALENCE = results  # printed in the report below

		# 5. Sheets at the start and the end, two in a row, the French and Arabic sheets, an A5 page: two documents.
		admin.call("PATCH", f"/admin/scanners/{sid}", {"folder": "Scans/Edges"})
		synced()
		edges = scan(
			[{"sheet": "fr"}, {**LETTER[0], "a5": True}, {"sheet": "ar"}, {"sheet": "fr"}, *INVOICE, SHEET],
			"Scans/Edges", 2, "split",
		)  # fmt: skip
		clean(edges[0], 1)
		self.assertIn("swisscom", clean(edges[1], 2))
		self.assertEqual(status()["batches"][0]["separators"], 4)

		# 6. A sheet that is not certainly a separator (written on): the whole feed is filed as one PDF.
		admin.call("PATCH", f"/admin/scanners/{sid}", {"folder": "Scans/Unclear"})
		synced()
		unclear = scan([*INVOICE, {"sheet": "en", "mark": True}, *LETTER], "Scans/Unclear", 1, "unclear")
		self.assertRegex(unclear[0]["name"], r"^Scan \d{4}-\d{2}-\d{2} \d{2}-\d{2}-\d{2}\.pdf$")
		self.assertEqual(pdf(unclear[0])[0], 4)

		# 7. Only separator sheets: nothing is filed until the administrator asks, then once only.
		admin.call("PATCH", f"/admin/scanners/{sid}", {"folder": "Scans/Only"})
		synced()
		self.wait("armed", lambda: status().get("armed"), 60)
		requests.post(FAKE + "/control/feed", json={"pages": [SHEET, SHEET]}, timeout=5).raise_for_status()
		held = self.wait("separators only", lambda: (st := status()).get("separators") and st, 240, 3)
		feed_id = held["batches"][0]["id"]
		self.assertEqual(held["batches"][0]["outcome"], "separators_only")
		self.assertEqual(folder("Scans/Only"), [])
		self.assertEqual(admin.post(f"/admin/scanners/{sid}/feeds/20261221-000000-ZZZZZZ/file-whole", {}).status_code, 400)
		filed = self.task(admin, admin.post(f"/admin/scanners/{sid}/feeds/{feed_id}/file-whole", {}))
		self.assertEqual(filed["state"], "done", filed)
		again = self.task(admin, admin.post(f"/admin/scanners/{sid}/feeds/{feed_id}/file-whole", {}))
		self.assertEqual(again["state"], "failed", "a second request files nothing")
		only = self.wait("filed as one document", lambda: arrived("Scans/Only", 1), 240, 3)
		self.assertEqual((len(only), pdf(only[0])[0]), (1, 2))

		# 8. A power cut during a separated feed, and again while its documents are being filed: no document twice.
		admin.call("PATCH", f"/admin/scanners/{sid}", {"folder": "Scans/Restart"})
		synced()
		self.wait("armed", lambda: status().get("armed"), 60)
		verified = status()["verified"]
		requests.post(FAKE + "/control/feed", json={"pages": [*INVOICE, SHEET, *LETTER, SHEET, *NOTES]}, timeout=5).raise_for_status()
		self.wait("feed journaled", lambda: (st := status()).get("pending") and not st.get("scanning"), 120)
		restarts = 0
		for when in ("after the scan", "while filing"):
			if when == "while filing":
				self.wait("a first document filed", lambda: status()["verified"] > verified or not status()["pending"], 300, 2)
			restarts = fake("/control/restart")["restart"]
			self.wait("restarted", lambda: fake("/control/state", "GET")["restarted"] >= restarts, 120, 2)
		self.wait("worker back", lambda: mine(admin, sid).get("worker_online") and status().get("armed") is not None, 120)
		restarted = self.wait("three documents", lambda: arrived("Scans/Restart", 3), 600, 3)
		self.assertEqual(len(restarted), 3, [f["name"] for f in restarted])
		self.assertEqual([pdf(f)[0] for f in restarted], [2, 1, 2])
		self.assertEqual([naming(f) for f in restarted], [r[1] for r in results])
		final = status()
		self.assertEqual((final["hold"], final["incomplete"], final["pending"]), (0, 0, 0))

		# The documents belong to the scanner's account only.
		for f in (*run_b, *edges):
			self.assertEqual(other.get(f"/drive/nodes/{f['id']}").status_code, 404)

		# 9. A page that cannot be read (a truncated JPEG) is never mistaken for a separator: never split.
		admin.call("PATCH", f"/admin/scanners/{sid}", {"folder": "Scans/Corrupt"})
		synced()
		self.wait("armed", lambda: status().get("armed"), 60)
		hold = status()["hold"]
		requests.post(FAKE + "/control/feed", json={"pages": [INVOICE[0], SHEET, {"corrupt": True}]}, timeout=5).raise_for_status()
		self.wait("feed handled", lambda: (st := status()).get("batches") and st["batches"][0]["pages"] == 3 and not st.get("pending"), 300, 3)
		after = status()
		self.assertIn(after["batches"][0]["outcome"], ("unclear", "failed"))
		corrupt = folder("Scans/Corrupt")
		# Filed whole with every page, or kept for the administrator: never divided, never a page lost.
		self.assertTrue((len(corrupt) == 1 and pdf(corrupt[0])[0] == 3) or after["hold"] == hold + 1, (corrupt, after))

		self.assertEqual(admin.call("DELETE", f"/admin/scanners/{sid}").status_code, 200)
		print(f"\nnaming equivalence (alone, in a batch): {self.EQUIVALENCE}")


# --- manual duplex with the QR control sheet (D-202) ---------------------------------------------------------------
DUPLEX_SHEET = {"duplex": True}


def side(k: int, n: int, **kw) -> dict:
	"""Page k of an n-page double-sided document, with words OCR reads reliably."""
	return {"lines": [f"PAGE {k} DE {n}", "Dossier recto verso", f"Contrat de bail - feuillet {(k + 1) // 2}",
	                  "Regie du Lac SA, Geneve", f"Reference R{k}{k}{k}"], **kw}  # fmt: skip


class TestDuplex(unittest.TestCase):
	wait = TestScanner.wait
	task = TestScanner.task

	def test_two_passes_become_one_document_in_reading_order(self):
		from pypdf import PdfReader

		admin = Client()
		admin.login(s.make_user("dxadmin", admin=True))
		owner_email = s.make_user("dxowner")
		owner = Client()
		owner.login(owner_email)
		other = Client()
		other.login(s.make_user("dxother"))
		self.assertEqual(owner.call("PUT", "/drive/scan-naming", {"mode": "suggest"}).status_code, 200)
		self.wait("scanner worker", lambda: admin.get("/admin/scanners").json()["worker_online"], 60)
		self.assertEqual(admin.call("PUT", "/admin/scanner-integration", {"enabled": True}).status_code, 200)
		fake("/control/unload")
		created = admin.post(
			"/admin/scanners",
			{"address": FAKE, "device_uuid": FAKE_UUID, "make_model": "Synthetic Test Scanner", "account": owner_email,
			 "folder": "Scans/DX", "resolution": 300, "ocr_languages": "fra+eng", "label": "Duplex scanner"},
		)  # fmt: skip
		self.assertEqual(created.status_code, 201, created.text)
		sid = created.json()["id"]
		self.addCleanup(lambda: admin.call("DELETE", f"/admin/scanners/{sid}"))  # whatever happens below
		self.assertEqual((created.json()["duplex"], created.json()["duplex_order"], created.json()["duplex_wait"]), (False, "reversed", 120))
		frappe.db.rollback()
		stored = frappe.db.sql(f"select token_secret from `{scanners.TABLE}` where name = %s", sid)[0][0]
		s.SECRETS_SEEN.add(decrypt(stored))
		frappe.db.rollback()
		bad = admin.call("PATCH", f"/admin/scanners/{sid}", {"duplex_wait": 5})
		self.assertEqual(bad.status_code, 400)
		on = admin.call("PATCH", f"/admin/scanners/{sid}", {"duplex": True, "separation": True, "duplex_wait": 30})
		self.assertEqual(on.status_code, 200, on.text)

		def status():
			return mine(admin, sid).get("status") or {}

		def session():
			return (status().get("duplex") or [{}])[0]

		def synced():
			for _ in range(2):
				seen = admin.get("/admin/scanners").json()["service"]["worker"]["seen_at"]
				self.wait("worker sync", lambda seen=seen: admin.get("/admin/scanners").json()["service"]["worker"]["seen_at"] != seen, 60)

		def folder(path):
			node = owner.get("/drive/root").json()["id"]
			for part in path.split("/"):
				items = {i["name"]: i for i in owner.get(f"/drive/nodes/{node}/children").json()["items"]}
				if part not in items:
					return []
				node = items[part]["id"]
			return sorted(owner.get(f"/drive/nodes/{node}/children").json()["items"], key=lambda i: i["name"])

		def load(pages):
			self.wait("armed", lambda: status().get("armed"), 90)
			started = fake("/control/state", "GET")["started"]
			requests.post(FAKE + "/control/feed", json={"pages": pages}, timeout=5).raise_for_status()
			self.wait("scan started", lambda: fake("/control/state", "GET")["started"] > started, 60)
			self.wait("feeder emptied", lambda: fake("/control/state", "GET")["loaded"] == 0, 120)

		def arrived(path, files, before=(), timeout=420):
			def check():
				new = [i for i in folder(path) if i["id"] not in before]
				return new if len(new) >= files and not status().get("pending") else None
			return self.wait(f"{files} file(s) in {path}", check, timeout, 3)

		def pages_text(node):
			import io

			link = owner.post(f"/drive/nodes/{node['id']}/download", {})
			self.assertEqual(link.status_code, 200, link.text)
			s.SECRETS_SEEN.add(link.json()["url"].rsplit("/", 1)[-1])
			body = requests.get(s.EDGE + link.json()["url"], timeout=60)
			reader = PdfReader(io.BytesIO(body.content))
			return [(p.extract_text() or "").upper() for p in reader.pages], [int(p.get("/Rotate", 0)) % 360 for p in reader.pages]

		def order(texts):
			found = []
			for t in texts:
				m = re.search(r"PAGE\s*(\d+)\s*DE\s*(\d+)", t)
				found.append(int(m.group(1)) if m else None)
			return found

		def move(path):
			admin.call("PATCH", f"/admin/scanners/{sid}", {"folder": path})
			synced()

		synced()
		timings = {}

		# 1. Three sheets: the duplex sheet on top, fronts 1, 3, 5; the turned-over stack gives 6, 4, 2.
		t0 = time.monotonic()
		load([DUPLEX_SHEET, side(1, 6), side(3, 6), side(5, 6)])
		self.wait("waiting for the backs", lambda: session().get("state") == "waiting", 120)
		self.assertEqual(session()["front_pages"], 3)
		self.assertEqual(folder("Scans/DX"), [], "nothing is filed before the second pass")
		load([side(6, 6), side(4, 6), side(2, 6)])
		files = arrived("Scans/DX", 1)
		timings["3 sheets"] = round(time.monotonic() - t0)
		self.assertEqual(len(files), 1)
		self.assertRegex(files[0]["name"], r"^Scan \d{4}-\d{2}-\d{2} \d{2}-\d{2}-\d{2}\.pdf$")
		texts, _ = pages_text(files[0])
		self.assertEqual(order(texts), [1, 2, 3, 4, 5, 6])
		self.assertFalse([t for t in texts if "RECTO-VERSO" in t.replace(" ", "") or "DOUBLE-SIDED" in t], "no control sheet")
		self.wait("completed", lambda: session().get("state") == "completed", 120)
		self.assertEqual(other.get(f"/drive/nodes/{files[0]['id']}").status_code, 404)
		# OCR and naming ran once, on the assembled document.
		from cloudy_drive import scannames

		def named():
			frappe.db.rollback()
			r = frappe.db.sql(f"select state from `{scannames.TABLE}` where node = %s", files[0]["id"], as_dict=True)
			return r and r[0].state != "reading" and r[0]
		self.wait("Drive read the assembled document", named, 240, 3)

		# 2. Turned backs with a blank reverse side, calibrated "upside down": one sheet blank on its back.
		move("Scans/DX2")
		admin.call("PATCH", f"/admin/scanners/{sid}", {"duplex_rotation": 180})
		synced()
		load([DUPLEX_SHEET, side(1, 4), side(3, 4)])
		self.wait("waiting", lambda: session().get("state") == "waiting", 120)
		load([{"blank": True, "rotate": 180}, side(2, 4, rotate=180)])
		files = arrived("Scans/DX2", 1)
		texts, rot = pages_text(files[0])
		self.assertEqual(len(texts), 4, "the blank back is kept")
		self.assertEqual(order(texts)[:3], [1, 2, 3])
		self.assertEqual(rot[1], 180, "the turned back is set upright by the PDF's rotation, losslessly")
		admin.call("PATCH", f"/admin/scanners/{sid}", {"duplex_rotation": 0})
		synced()

		# 3. Different page counts: never merged; the administrator files each pass on its own.
		move("Scans/DX3")
		load([DUPLEX_SHEET, side(1, 4), side(3, 4)])
		self.wait("waiting", lambda: session().get("state") == "waiting", 120)
		load([side(4, 4)])
		self.wait("recovery", lambda: session().get("state") == "recovery", 180)
		self.assertEqual((session()["reason"], session()["front_pages"], session()["back_pages"]), ("page_count", 2, 1))
		self.assertEqual(folder("Scans/DX3"), [])
		filed = self.task(admin, admin.post(f"/admin/scanners/{sid}/duplex/{session()['id']}/file", {}))
		self.assertEqual(filed["state"], "done", filed)
		files = arrived("Scans/DX3", 2)
		self.assertEqual(sorted(len(pages_text(f)[0]) for f in files), [1, 2], "the sheet left out, every page filed")
		again = self.task(admin, admin.post(f"/admin/scanners/{sid}/duplex/{session()['id']}/file", {}))
		self.assertEqual(again["state"], "failed", "decided once only")

		# 4. No second pass: after the waiting period the fronts wait for a decision; discarded on request.
		move("Scans/DX4")
		load([DUPLEX_SHEET, side(1, 2)])
		self.wait("expired", lambda: session().get("state") == "recovery" and session().get("reason") == "expired", 150, 3)
		self.assertEqual(self.task(admin, admin.post(f"/admin/scanners/{sid}/duplex/{session()['id']}/discard", {}))["state"], "done")
		self.wait("discarded", lambda: session().get("state") == "discarded", 60)
		self.assertEqual(folder("Scans/DX4"), [])

		# 5. A separator sheet inside a duplex session: never guessed; filed whole on request.
		move("Scans/DX5")
		load([DUPLEX_SHEET, side(1, 2), SHEET, side(3, 4)])
		self.wait("recovery", lambda: session().get("state") == "recovery", 180)
		self.assertEqual(session()["reason"], "control_sheet")
		self.assertEqual(self.task(admin, admin.post(f"/admin/scanners/{sid}/duplex/{session()['id']}/file", {}))["state"], "done")
		self.assertEqual(len(pages_text(arrived("Scans/DX5", 1)[0])[0]), 3)

		# 6. The worker restarts between the passes: the session survives.
		move("Scans/DX6")
		load([DUPLEX_SHEET, side(1, 4), side(3, 4)])
		self.wait("waiting", lambda: session().get("state") == "waiting", 120)
		n = fake("/control/restart")["restart"]
		self.wait("restarted", lambda: fake("/control/state", "GET")["restarted"] >= n, 120, 2)
		self.wait("worker back", lambda: status().get("armed") is not None and mine(admin, sid).get("worker_online"), 120)
		load([side(4, 4), side(2, 4)])
		files = arrived("Scans/DX6", 1)
		self.assertEqual(order(pages_text(files[0])[0]), [1, 2, 3, 4])

		# 7. Calibration: the six numbered pages, the backs fed upside down; measured, nothing filed, then applied.
		move("Scans/DX7")
		load([DUPLEX_SHEET, {"calib": 1}, {"calib": 3}, {"calib": 5}])
		self.wait("waiting", lambda: session().get("state") == "waiting", 120)
		load([{"calib": 6, "rotate": 180}, {"calib": 4, "rotate": 180}, {"calib": 2, "rotate": 180}])
		cal = self.wait("calibrated", lambda: session().get("cal_ok") is not None and session(), 180)
		self.assertEqual((cal["cal_ok"], cal["cal_order"], cal["cal_rotation"]), (True, "reversed", 180))
		self.assertEqual(folder("Scans/DX7"), [])

		# 8. Separation is back to the scanner's setting once the sessions are over: two documents.
		move("Scans/DX8")
		split = (load([*INVOICE, SHEET, *LETTER]), arrived("Scans/DX8", 2))[1]
		self.assertEqual(len(split), 2)
		self.assertEqual(status()["batches"][0]["outcome"], "split")
		final = status()
		self.assertEqual((final["hold"], final["pending"], final["duplex_waiting"]), (0, 0, 0))
		self.assertEqual(admin.call("DELETE", f"/admin/scanners/{sid}").status_code, 200)
		print(f"\nduplex timings (paper loaded to verified, s): {timings}")
