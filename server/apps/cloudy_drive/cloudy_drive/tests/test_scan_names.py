"""Names for scanned documents in Drive (D-174, D-182): the office worker's text layer is simulated with a
synthetic layout; suggestion, automatic mode, collisions, Undo, privacy. Synthetic data only."""

import hashlib
import json
import uuid

import frappe
from cloudy_core.api.router import ApiError
from cloudy_core.storage import doctext
from cloudy_core.tests import test_storage
from cloudy_core.tests.utils import purge_test_app_data

from cloudy_drive import drive, scannames

SCAN = json.dumps({"v": 1, "kind": "scan", "client": "ios", "pages": 1, "ocr": "on-device"})


def layout(*lines):
	return {
		"pages": [
			{
				"w": 595,
				"h": 842,
				"lines": [
					{"t": t, "x": 60, "y": 60 + 14 * i, "w": 300, "s": s} for i, (s, t) in enumerate(lines)
				],
			}
		]
	}


INVOICE = layout(
	(16, "FACTURE"),
	(9, "Swisscom (Suisse) SA"),
	(9, "Date de facture: 05.12.2026"),
	(9, "Période: décembre 2026"),
	(9, "Total à payer CHF 79.00"),
	(9, "IBAN CH93 0076 2011 6238 5295 7"),
)


class TestScanNames(test_storage.StorageCase):
	def setUp(self):
		super().setUp()
		frappe.db.set_value("User", self.user, "language", "fr")  # labels follow the account's language

	def tearDown(self):
		purge_test_app_data()
		super().tearDown()

	def scan(self, title="Scan 2026-12-18 14-05-00.pdf", source=SCAN, content_type="application/pdf"):
		sha = hashlib.sha256(uuid.uuid4().bytes).hexdigest()
		up = self.ticket(sha=sha, content_type=content_type)
		_intent, done = self.finish(up["upload_id"], sha=sha)
		root = drive.root_of(self.user).name
		ref = frappe.get_doc("Cloudy Object Ref", done["ref_id"])
		node = drive.attach(self.user, self.user, root, None, title, ref, "rename", None, source)
		frappe.db.set_value("Drive Node", node, "content_type", content_type)
		scannames.on_file_added(node, source)
		return node

	def read(self, node, result=INVOICE):
		job = frappe.db.sql(f"select name from `{doctext.TABLE}` where subject = %s", node)
		self.assertTrue(job, "a text read was queued")
		frappe.db.sql(f"update `{doctext.TABLE}` set state = 'processing' where name = %s", job[0][0])
		doctext.done(job[0][0], result)

	def test_a_scan_gets_a_suggestion_and_is_renamed_only_when_chosen(self):
		node = self.scan()
		self.read(node)
		[s] = scannames.pending(self.user)
		self.assertEqual(
			(s["id"], s["suggestion"], s["type"]), (node, "Facture - Swisscom - 2026-12.pdf", "invoice")
		)
		self.assertEqual(
			drive.node(node).title, "Scan 2026-12-18 14-05-00.pdf", "suggest mode never renames by itself"
		)
		stored = json.dumps(
			frappe.db.sql(f"select * from `{scannames.TABLE}` where node = %s", node, as_dict=True),
			default=str,
		)
		self.assertNotIn("CH93", stored)  # no text, no numbers: only the name, type and field kinds
		self.assertNotIn("79.00", stored)
		self.assertFalse(frappe.db.sql(f"select 1 from `{doctext.TABLE}` where subject = %s", node))
		applied = scannames.apply(self.user, node)
		self.assertEqual(applied["node"]["name"], "Facture - Swisscom - 2026-12.pdf")
		self.assertEqual(scannames.pending(self.user), [])
		scannames.undo(self.user, node)
		self.assertEqual(drive.node(node).title, "Scan 2026-12-18 14-05-00.pdf")
		scannames.apply(self.user, node, "Ma facture.pdf")  # the person's own edit
		self.assertEqual(drive.node(node).title, "Ma facture.pdf")
		drive.update(self.user, node, "Renamed later.pdf", None, None)
		with self.assertRaises(ApiError):  # Undo never overrides a later rename
			scannames.undo(self.user, node)

	def test_taken_names_get_the_date_then_the_time_and_automatic_mode_renames(self):
		scannames.save_prefs(self.user, {"mode": "auto"})
		first, second, third = self.scan("Scan 1.pdf"), self.scan("Scan 2.pdf"), self.scan("Scan 3.pdf")
		for n in (first, second, third):
			self.read(n)
		titles = [drive.node(n).title for n in (first, second, third)]
		self.assertEqual(titles[0], "Facture - Swisscom - 2026-12.pdf")
		self.assertTrue(titles[1].startswith("Facture - Swisscom - 2026-12 - 20"), titles)  # the scan date
		self.assertEqual(len(set(titles)), 3, "nothing is overwritten")
		frappe.db.set_value("User", self.user, "language", "en")
		english = self.scan("Scan 4.pdf")
		self.read(english)
		self.assertTrue(drive.node(english).title.startswith("Invoice - Swisscom - 2026-12"))
		kinds = frappe.get_all("Cloudy Notification", filters={"user": self.user}, pluck="kind")
		self.assertIn("drive.scan.renamed", kinds)
		scannames.undo(self.user, first)
		self.assertEqual(drive.node(first).title, "Scan 1.pdf")

	def test_uncertain_off_not_a_scan_and_unreadable_keep_their_names(self):
		uncertain = self.scan("Scan u.pdf")
		self.read(
			uncertain,
			layout(
				(9, "Lorem ipsum dolor sit amet consectetur"), (9, "adipiscing elit sed do eiusmod tempor")
			),
		)
		unreadable = self.scan("Scan x.pdf")
		job = frappe.db.sql(f"select name from `{doctext.TABLE}` where subject = %s", unreadable)[0][0]
		frappe.db.sql(f"update `{doctext.TABLE}` set state = 'processing' where name = %s", job)
		doctext.failed(job, permanent=True)
		self.assertEqual(scannames.pending(self.user), [])
		self.assertEqual(scannames.state_of(self.user, uncertain)["state"], "none")
		self.assertEqual(scannames.state_of(self.user, unreadable)["state"], "none")
		plain = self.scan("upload.pdf", source=json.dumps({"v": 1, "kind": "upload"}))
		self.assertIsNone(scannames.state_of(self.user, plain), "ordinary uploads are never read")
		scannames.save_prefs(self.user, {"mode": "off"})
		self.assertIsNone(scannames.state_of(self.user, self.scan("Scan off.pdf")))

	def test_known_people_and_the_account_name_appear_in_identity_documents(self):
		frappe.db.set_value("User", self.user, "first_name", "Synthetic")
		saved = scannames.save_prefs(self.user, {"known_people": ["Léa Modèle", " x ", "Léa Modèle"]})
		self.assertEqual(saved["known_people"], ["Léa Modèle"])
		node = self.scan()
		self.read(
			node, layout((16, "Carte d'identité"), (9, "Nom: MODELE Prénom: LÉA"), (9, "Né le 01.02.1990"))
		)
		self.assertEqual(scannames.pending(self.user)[0]["suggestion"], "Carte d'identité - Léa Modèle.pdf")
		with self.assertRaises(ApiError):
			scannames.save_prefs(self.user, {"mode": "always"})
