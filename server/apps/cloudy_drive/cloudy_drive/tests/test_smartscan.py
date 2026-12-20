"""Drive and Smart Scan (D-192): documents linked to Agenda and Tempo, files read where they are, default
folders, saved originals. Synthetic files only."""

import hashlib
import uuid

import frappe
from cloudy_core import apps
from cloudy_core.docintel import service
from cloudy_core.identity import accounts
from cloudy_core.storage import doctext
from cloudy_core.tests import test_storage
from cloudy_core.tests.utils import call, make_user, purge_test_app_data

from cloudy_drive import drive

ZONE = "Europe/Zurich"


def uid() -> str:
	return str(uuid.uuid4())


class TestSmartScanDrive(test_storage.StorageCase):
	def setUp(self):
		super().setUp()
		self.was = {a: apps.enabled(a) for a in ("agenda", "tempo")}
		for a in self.was:
			apps.set_enabled("Administrator", a, True)
		self.me = make_user("ssdrive", apps=("drive", "agenda", "tempo"))
		self.partner = make_user("sspartner", apps=("drive", "agenda", "tempo"))
		self.no_drive = make_user("ssnodrive", apps=("agenda",))
		frappe.db.commit()

	def tearDown(self):
		frappe.db.rollback()
		for a, on in self.was.items():
			apps.set_enabled("Administrator", a, on)
		purge_test_app_data()
		super().tearDown()

	def file(self, user=None, title="scan.pdf", content_type="application/pdf", sha=None):
		user = user or self.me
		sha = sha or hashlib.sha256(uuid.uuid4().bytes).hexdigest()
		up = self.ticket(user=user, sha=sha, size=1000, content_type=content_type, filename=title)
		_, done = self.finish(up["upload_id"], size=1000, sha=sha)
		root = drive.root_of(user).name
		ref = frappe.get_doc("Cloudy Object Ref", done["ref_id"])
		node = drive.attach(user, user, root, None, title, ref, "rename")
		frappe.db.commit()
		return node

	def event(self, user, **body):
		status, out = call(
			"POST",
			"agenda/events",
			{"id": uid(), "time_zone": ZONE, "title": "Dentist", "start_local": "2027-01-19T14:30", **body},
			as_user=user,
		)
		self.assertEqual(status, 201, out)
		return out["event"]

	def test_linked_document_follows_each_viewers_drive_permission(self):
		node = self.file()
		partner = {"id": accounts.get_account(self.partner).name, "role": "editor"}
		e = self.event(self.me, document=node, people=[partner])
		self.assertEqual((e["document"]["available"], e["document"]["name"]), (True, "scan.pdf"))
		# Sharing the appointment does not share the file.
		theirs = call("GET", f"agenda/events/{e['id']}", as_user=self.partner)[1]
		self.assertEqual(theirs["document"], {"id": node, "available": False})
		drive.share(self.me, node, self.partner, "viewer")
		frappe.db.commit()
		theirs = call("GET", f"agenda/events/{e['id']}", as_user=self.partner)[1]
		self.assertTrue(theirs["document"]["available"])
		# In the trash, the link shows as unavailable; restored, it works again.
		drive.trash(self.me, node)
		frappe.db.commit()
		self.assertFalse(call("GET", f"agenda/events/{e['id']}", as_user=self.me)[1]["document"]["available"])
		drive.restore(self.me, node)
		frappe.db.commit()
		self.assertTrue(call("GET", f"agenda/events/{e['id']}", as_user=self.me)[1]["document"]["available"])
		# Deleting the appointment leaves the file alone.
		self.assertEqual(call("DELETE", f"agenda/events/{e['id']}", as_user=self.me)[0], 204)
		self.assertFalse(drive.node(node).trashed)

	def test_only_a_document_one_can_open_can_be_linked(self):
		theirs = self.file(user=self.partner, title="private.pdf")
		status, err = call(
			"POST",
			"tempo/items",
			{"id": uid(), "time_zone": ZONE, "title": "Facture", "due": "2027-02-04", "document": theirs},
			as_user=self.me,
		)
		self.assertEqual((status, err["code"]), (404, "document_unavailable"))
		mine = self.file(title="facture.pdf")
		status, item = call(
			"POST",
			"tempo/items",
			{"id": uid(), "time_zone": ZONE, "title": "Facture", "due": "2027-02-04", "document": mine},
			as_user=self.me,
		)
		self.assertEqual((status, item["document"]["name"]), (201, "facture.pdf"))
		status, item = call("PATCH", f"tempo/items/{item['id']}", {"document": None}, as_user=self.me)
		self.assertEqual((status, item["document"]), (200, None))

	def test_without_drive_a_link_is_unavailable(self):
		node = self.file()
		e = self.event(self.me, document=node)
		frappe.db.sql("update agenda_event set owner_user = %s where id = %s", (self.no_drive, e["id"]))
		frappe.db.commit()
		seen = call("GET", f"agenda/events/{e['id']}", as_user=self.no_drive)[1]
		self.assertEqual(seen["document"], {"id": node, "available": False})

	def test_a_drive_file_already_linked_is_reported(self):
		pdf = self.file(title="facture.pdf")
		e = self.event(self.me, document=pdf)
		_, out = call(
			"POST", "scan/analyses", {"id": uid(), "source": "tempo", "drive_file": pdf}, as_user=self.me
		)
		aid = out["analysis"]["id"]
		# The analysis is finished by hand: the office worker does not run in tests.
		service.on_text(
			"scan", f"{aid}:0", self.me, {"pages": [{"w": 1, "h": 1, "lines": [{"t": "Facture"}]}]}
		)
		frappe.db.commit()
		got = call("GET", f"scan/analyses/{aid}", as_user=self.me)[1]
		self.assertEqual([(d["app"], d["id"]) for d in got["duplicates"]], [("agenda", e["id"])])

	def test_drive_files_are_read_where_they_are(self):
		pdf = self.file()
		status, out = call(
			"POST",
			"scan/analyses",
			{"id": uid(), "source": "drive", "drive_file": pdf, "today": "2027-01-10"},
			as_user=self.me,
		)
		self.assertEqual(status, 201, out)
		a = out["analysis"]
		self.assertEqual((a["state"], a["drive_file"]), ("reading", pdf))
		pending = frappe.db.sql(
			f"select object_key from `{doctext.TABLE}` where app = 'scan' and subject = %s", f"{a['id']}:0"
		)
		self.assertEqual(len(pending), 1)
		picture = self.file(title="card.jpg", content_type="image/jpeg")
		_, out = call(
			"POST", "scan/analyses", {"id": uid(), "source": "home", "drive_file": picture}, as_user=self.me
		)
		blob = service._row(out["analysis"]["id"]).pages[0]["blob"]
		self.assertTrue(frappe.db.exists("Cloudy Media Item", blob))  # its preview is made, then read
		# Someone without access to the file is refused, as if it did not exist.
		status, _ = call(
			"POST", "scan/analyses", {"id": uid(), "source": "home", "drive_file": pdf}, as_user=self.partner
		)
		self.assertEqual(status, 404)
		text = self.file(title="notes.txt", content_type="text/plain")
		status, _ = call(
			"POST", "scan/analyses", {"id": uid(), "source": "home", "drive_file": text}, as_user=self.me
		)
		self.assertEqual(status, 415)

	def test_default_folders(self):
		root = drive.root_of(self.me).name
		folder = drive.create_folder(self.me, root, "Rendez-vous").name
		theirs = drive.create_folder(self.partner, drive.root_of(self.partner).name, "Private").name
		frappe.db.commit()
		status, p = call("PUT", "scan/settings", {"agenda_folder": folder}, as_user=self.me)
		self.assertEqual(
			(status, p["agenda_folder"]), (200, {"id": folder, "name": "Rendez-vous", "available": True})
		)
		status, _ = call("PUT", "scan/settings", {"tempo_folder": theirs}, as_user=self.me)
		self.assertEqual(status, 404)
		drive.trash(self.me, folder)
		frappe.db.commit()
		p = call("GET", "scan/settings", as_user=self.me)[1]
		self.assertEqual(p["agenda_folder"], {"id": folder, "name": None, "available": False})

	def test_saving_the_original_reuses_the_uploaded_bytes(self):
		"""A scan's file saved to Drive afterwards: Drive's upload sees the same bytes and attaches them."""
		sha = hashlib.sha256(b"synthetic scan").hexdigest()
		aid = uid()
		service._insert(self.me, aid, "home", frappe.utils.getdate(), [], "uploading")
		up = self.ticket(user=self.me, sha=sha, size=1000, app="scan", content_type="image/jpeg")
		row = service._row(aid, lock=True)
		row.pages.append(
			{"kind": "image", "ct": "image/jpeg", "state": "uploading", "upload": up["upload_id"], "sha": sha}
		)
		service._save_pages(row)
		self.finish(up["upload_id"], size=1000, sha=sha)
		frappe.db.commit()
		# The scan's own commit hook took the file and started its reading (preview, then OCR).
		page = service._row(aid).pages[0]
		self.assertEqual(page["state"], "ocr")
		self.assertTrue(frappe.db.exists("Cloudy Media Item", page["blob"]))
		root = drive.root_of(self.me).name
		status, out = call(
			"POST",
			"drive/uploads",
			{
				"parent_id": root,
				"name": "Scan 2027-01-10.jpg",
				"size": 1000,
				"content_type": "image/jpeg",
				"sha256": sha,
				"source": {"v": 1, "kind": "scan", "client": "web"},
			},
			as_user=self.me,
		)
		self.assertEqual((status, out["status"]), (200, "completed"), out)
		self.assertEqual(out["node"]["name"], "Scan 2027-01-10.jpg")
		# Ending the analysis keeps the copy in Drive (the bytes are shared, never released under it).
		service.discard(self.me, aid)
		frappe.db.commit()
		blob = frappe.db.get_value("Cloudy Object Ref", {"app": "drive", "user": self.me}, "blob")
		self.assertEqual(frappe.db.get_value("Cloudy Blob", blob, "state"), "committed")
		self.assertFalse(frappe.db.exists("Cloudy Object Ref", {"app": "scan", "user": self.me}))

	# --- D-195 -----------------------------------------------------------------------------------------------

	def card(self, user=None, name="Test sspartner", first=20, second=34):
		import datetime as dt

		today = dt.date.today()
		fmt = lambda n: (today + dt.timedelta(days=n)).strftime("%d.%m.%Y")  # noqa: E731
		lines = [
			"CABINET DENTAIRE DU LAC",
			"Rue des Tilleuls 12",
			"1260 Nyon",
			name,
			"Vos prochains rendez-vous:",
			f"{fmt(first)} 13 h 30",
			f"{fmt(second)} 13 h 00",
		]
		text = {
			"pages": [
				{"w": 300, "h": 200, "lines": [{"t": t, "y": 10 + 12 * i} for i, t in enumerate(lines)]}
			]
		}
		status, out = call(
			"POST",
			"scan/analyses",
			{"id": uid(), "source": "agenda", "today": today.isoformat(), "text": text},
			as_user=user or self.me,
		)
		self.assertEqual(status, 201, out)
		return out["analysis"]

	def test_original_name_follows_the_naming_mode(self):
		frappe.db.set_value("User", self.me, "language", "fr")
		for mode, named in (("auto", True), ("suggest", True), ("off", False)):
			self.assertEqual(
				call("PUT", "drive/scan-naming", {"mode": mode, "known_people": []}, as_user=self.me)[0], 200
			)
			doc = self.card()["result"]["document_name"]
			self.assertEqual(doc["mode"], mode)
			# The person the card names is an account that can use Agenda: the engine knows them.
			self.assertEqual(doc["name"], "Rendez-vous chez le dentiste - Test" if named else None)

	def test_one_original_for_every_appointment_of_the_card(self):
		node = self.file(title="Rendez-vous chez le dentiste - Test.pdf")
		a = self.card()
		status, out = call(
			"POST",
			"agenda/scan-appointments",
			{"scan": a["id"], "time_zone": ZONE, "document": node},
			as_user=self.me,
		)
		self.assertEqual(status, 201, out)
		self.assertEqual(len(out["created"]), 2)
		self.assertEqual({e["document"]["id"] for e in out["created"]}, {node})  # one file, never a copy each
		files = frappe.db.count("Drive Node", {"owner_user": self.me, "kind": "file", "trashed": 0})
		self.assertEqual(files, 1)
		# The person concerned sees the appointments, not the private file.
		for e in out["created"]:
			theirs = call("GET", f"agenda/events/{e['id']}", as_user=self.partner)[1]
			self.assertEqual(theirs["document"], {"id": node, "available": False})
		# Deleting the appointments leaves the file in Drive.
		for e in out["created"]:
			self.assertEqual(call("DELETE", f"agenda/events/{e['id']}", as_user=self.me)[0], 204)
		self.assertFalse(frappe.db.get_value("Drive Node", node, "trashed"))

	# --- iPhone acceptance of 2026-12-20 -------------------------------------------------------------------

	def test_an_original_already_named_is_accepted_in_my_drive_and_a_folder(self):
		"""The iPhone and the web send `source.naming: "off"` with an original Smart Scan already named
		(Automatic mode). The upload schema refused it (400), so saving with the original never worked."""
		folder = call(
			"POST",
			"drive/folders",
			{"parent_id": drive.root_of(self.me).name, "name": "Rendez-vous"},
			as_user=self.me,
		)[1]
		root = drive.root_of(self.me).name
		# Drive holds a few unfinished uploads per person: three cover My Drive, a folder and an older client.
		for parent, source in (
			(
				root,
				{"v": 1, "kind": "scan", "client": "ios", "pages": 2, "ocr": "on-device", "naming": "off"},
			),
			(folder["id"], {"v": 1, "kind": "scan", "client": "web", "naming": "off"}),
			(folder["id"], {"v": 1, "kind": "scan", "client": "ios", "pages": 1, "ocr": "on-device"}),
		):
			with self.subTest(parent=parent, source=source):
				status, out = call(
					"POST",
					"drive/uploads",
					{
						"parent_id": parent,
						"name": "Rendez-vous chez le dentiste - Test.pdf",
						"size": 1000,
						"content_type": "application/pdf",
						"sha256": hashlib.sha256(uuid.uuid4().bytes).hexdigest(),
						"on_conflict": "rename",
						"source": source,
					},
					as_user=self.me,
				)
				self.assertEqual(status, 201, out)
				self.assertTrue(out["upload_id"])
		status, err = call(
			"POST",
			"drive/uploads",
			{
				"parent_id": folder["id"],
				"name": "x.pdf",
				"size": 10,
				"source": {"v": 1, "kind": "scan", "naming": "auto"},  # only "off" exists
			},
			as_user=self.me,
		)
		self.assertEqual(status, 400, err)

	def test_one_original_for_reviewed_past_appointments_of_someone_without_drive(self):
		"""Two past appointments ticked in the review, for a person who has Agenda but not Drive: both link the
		scanner's one file; the person sees the appointments, never the file."""
		node = self.file(title="Rendez-vous chez le dentiste - Test.pdf")
		a = self.card(name="Test ssnodrive", first=-32, second=-18)
		self.assertEqual(a["result"]["appointment"]["auto"]["ready"], [])
		status, out = call(
			"POST",
			"agenda/scan-appointments",
			{"scan": a["id"], "time_zone": ZONE, "document": node, "reviewed": [{"item": 0}, {"item": 1}]},
			as_user=self.me,
		)
		self.assertEqual(status, 201, out)
		self.assertEqual(len(out["created"]), 2)
		self.assertEqual({e["document"]["id"] for e in out["created"]}, {node})
		self.assertEqual(out["concerns"], accounts.get_account(self.no_drive).name)
		self.assertEqual(
			frappe.db.count("Drive Node", {"owner_user": self.me, "kind": "file", "trashed": 0}), 1
		)
		for e in out["created"]:
			theirs = call("GET", f"agenda/events/{e['id']}", as_user=self.no_drive)[1]
			self.assertEqual(theirs["document"], {"id": node, "available": False})
		# Deleting one keeps the file and the other's link.
		first, second = out["created"]
		call("DELETE", f"agenda/events/{first['id']}", as_user=self.me)
		self.assertFalse(frappe.db.get_value("Drive Node", node, "trashed"))
		mine = call("GET", f"agenda/events/{second['id']}", as_user=self.me)[1]
		self.assertEqual((mine["document"]["id"], mine["document"]["available"]), (node, True))
