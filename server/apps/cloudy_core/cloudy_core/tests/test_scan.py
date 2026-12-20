"""Smart Scan analyses (D-192): sources, access, reading, expiry. Synthetic documents only."""

import datetime as dt
import json
import uuid

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import add_to_date, now_datetime

from cloudy_core import apps
from cloudy_core.docintel import service
from cloudy_core.tests.utils import call, cleanup, make_user


def uid() -> str:
	return str(uuid.uuid4())


def layout(*lines: str, c: float | None = None) -> dict:
	return {
		"pages": [
			{
				"w": 400,
				"h": 250,
				"lines": [
					{"t": t, "x": 10, "y": 20 * i, "s": 10, **({"c": c} if c is not None else {})}
					for i, t in enumerate(lines)
				],
			}
		]
	}


CARD = ("Rendez-vous", "Cabinet médical Test", "Mardi 19 janvier 2027 à 14h30")
TODAY = "2027-01-10"


class TestScan(IntegrationTestCase):
	def setUp(self):
		self.was = {a: apps.enabled(a) for a in ("agenda", "tempo")}
		for a in ("agenda", "tempo"):
			apps.set_enabled("Administrator", a, True)
		self.me = make_user("scanme", apps=("agenda", "tempo", "drive"))
		self.tempo_only = make_user("scantempo", apps=("tempo",))
		self.lens_only = make_user("scanlens", apps=("lens",))
		frappe.db.commit()

	def tearDown(self):
		frappe.db.rollback()
		for u in (self.me, self.tempo_only, self.lens_only):
			service.purge_user(u)
		frappe.db.commit()
		for a, on in self.was.items():
			apps.set_enabled("Administrator", a, on)
		cleanup()

	def analyse(self, user=None, source="agenda", **body):
		body = {"id": uid(), "source": source, "today": TODAY, **body}
		return call("POST", "scan/analyses", body, as_user=user or self.me)

	# --- device text --------------------------------------------------------------------------------

	def test_device_text_gives_a_proposal_at_once(self):
		status, out = self.analyse(text=layout(*CARD))
		self.assertEqual(status, 201, out)
		a = out["analysis"]
		self.assertEqual(a["state"], "ready")
		self.assertEqual(a["result"]["appointment"]["date"]["value"], "2027-01-19")
		self.assertEqual(a["result"]["classification"]["destination"], "agenda")
		self.assertEqual(sorted(a["destinations"]), ["agenda", "drive", "tempo"])
		status, again = call("GET", f"scan/analyses/{a['id']}", as_user=self.me)
		self.assertEqual((status, again["result"]["appointment"]["start"]["value"]), (200, "14:30"))
		# Nothing of the text is kept in the database.
		stored = frappe.db.sql(f"select pages from `{service.TABLE}` where name = %s", a["id"])[0][0]
		self.assertNotIn("janvier", stored)

	def test_reader_confidence_reaches_the_fields(self):
		_, out = self.analyse(text=layout(*CARD, c=0.3))
		self.assertEqual(out["analysis"]["result"]["appointment"]["date"]["note"], "uncertain_reading")

	def test_retry_returns_the_same_analysis_and_ids_are_personal(self):
		body = {"id": uid(), "source": "agenda", "today": TODAY, "text": layout(*CARD)}
		first = call("POST", "scan/analyses", body, as_user=self.me)[1]["analysis"]
		second = call("POST", "scan/analyses", body, as_user=self.me)[1]["analysis"]
		self.assertEqual(first["id"], second["id"])
		self.assertEqual(
			frappe.db.sql(f"select count(*) from `{service.TABLE}` where name = %s", first["id"])[0][0], 1
		)
		status, out = call("POST", "scan/analyses", {**body, "source": "home"}, as_user=self.tempo_only)
		self.assertEqual((status, out["code"]), (409, "id_taken"))
		status, _ = call("GET", f"scan/analyses/{first['id']}", as_user=self.tempo_only)
		self.assertEqual(status, 404)

	def test_discard(self):
		_, out = self.analyse(text=layout(*CARD))
		status, _ = call("DELETE", f"scan/analyses/{out['analysis']['id']}", as_user=self.me)
		self.assertEqual(status, 204)
		self.assertEqual(call("GET", f"scan/analyses/{out['analysis']['id']}", as_user=self.me)[0], 404)

	# --- access -------------------------------------------------------------------------------------

	def test_access_follows_the_apps(self):
		status, out = self.analyse(user=self.lens_only, source="home", text=layout(*CARD))
		self.assertEqual((status, out["code"]), (403, "app_unavailable"))
		status, out = self.analyse(user=self.tempo_only, source="agenda", text=layout(*CARD))
		self.assertEqual((status, out["code"]), (403, "app_unavailable"))
		status, out = self.analyse(user=self.tempo_only, source="home", text=layout(*CARD))
		self.assertEqual(status, 201, out)
		self.assertEqual(out["analysis"]["destinations"], ["tempo"])
		# Agenda turned off for everyone: a scan started from it is refused.
		apps.set_enabled("Administrator", "agenda", False)
		frappe.db.commit()
		status, out = self.analyse(source="agenda", text=layout(*CARD))
		self.assertEqual(status, 403)

	def test_drive_file_needs_drive_and_a_file_one_can_open(self):
		status, _ = self.analyse(user=self.tempo_only, source="home", drive_file=uid())
		self.assertEqual(status, 403)
		status, out = self.analyse(source="drive", drive_file=uid())
		self.assertEqual((status, out["code"]), (404, "not_found"))

	def test_exactly_one_source_of_text(self):
		status, _ = self.analyse(text=layout(*CARD), drive_file=uid())
		self.assertEqual(status, 400)
		status, _ = self.analyse()
		self.assertEqual(status, 400)

	# --- files --------------------------------------------------------------------------------------

	def test_files_get_scan_tickets_and_are_checked(self):
		import base64

		from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

		from cloudy_core.storage import engine

		gb = 1024**3
		frappe.local.conf.cloudy_transfer_signing_key = base64.b64encode(
			Ed25519PrivateKey.generate().private_bytes_raw()
		).decode()
		engine.report_volume(
			{
				"ready": True,
				"writable": True,
				"total_bytes": 1000 * gb,
				"free_bytes": 500 * gb,
				"floor_bytes": 50 * gb,
				"storage_id": "test",
				"fs_uuid": "test",
			}
		)
		self.addCleanup(frappe.local.conf.pop, "cloudy_transfer_signing_key", None)
		self.addCleanup(
			lambda: (frappe.db.delete("Cloudy Storage Volume", engine.VOLUME), frappe.db.commit())
		)
		frappe.db.commit()
		files = [{"size": 1000 + i, "content_type": "image/jpeg"} for i in range(2)]
		status, out = self.analyse(files=files)
		self.assertEqual(status, 201, out)
		self.assertEqual(out["analysis"]["state"], "uploading")
		self.assertEqual([u["status"] for u in out["uploads"]], ["ticketed", "ticketed"])
		apps_of = {
			frappe.db.get_value("Cloudy Upload Session", u["upload_id"], "app") for u in out["uploads"]
		}
		self.assertEqual(apps_of, {"scan"})
		too_many = [{"size": 10, "content_type": "image/png"}] * 9
		self.assertEqual(self.analyse(files=too_many)[0], 400)
		mixed = [{"size": 10, "content_type": "application/pdf"}, {"size": 10, "content_type": "image/png"}]
		self.assertEqual(self.analyse(files=mixed)[0], 400)
		self.assertEqual(self.analyse(files=[{"size": 10, "content_type": "text/plain"}])[0], 415)
		big = [{"size": service.MAX_FILE_BYTES + 1, "content_type": "application/pdf"}]
		self.assertEqual(self.analyse(files=big)[0], 413)

	def _reading(self, kinds: list[str]):
		"""An analysis whose files are stored (synthetic blob names) and being read."""
		aid = uid()
		pages = [
			{
				"kind": k,
				"ct": "application/pdf" if k == "pdf" else "image/jpeg",
				"state": "stored",
				"blob": uid(),
			}
			for k in kinds
		]
		service._insert(self.me, aid, "home", dt.date(2027, 1, 10), pages, "reading")
		frappe.db.commit()
		return aid

	def _set_page(self, aid: str, i: int, **values):
		row = service._row(aid, lock=True)
		row.pages[i].update(values)
		service._save_pages(row)

	def test_pdf_text_layer_and_picture_lines_are_read_together(self):
		aid = self._reading(["image", "pdf"])
		self._set_page(aid, 0, state="ocr_leased")
		self._set_page(aid, 1, state="text")
		box = lambda y: [0.1, y, 0.9, y, 0.9, y + 0.03, 0.1, y + 0.03]  # noqa: E731
		self.assertTrue(
			service.ocr_report(
				{
					"asset": f"scan:{aid}:0",
					"lines": [
						{"text": "Facture", "score": 0.98, "box": box(0.05)},
						{"text": "Total à payer CHF 108.10", "score": 0.95, "box": box(0.2)},
					],
				}
			)
		)
		self.assertEqual(call("GET", f"scan/analyses/{aid}", as_user=self.me)[1]["state"], "reading")
		service.on_text("scan", f"{aid}:1", self.me, layout("Payable jusqu'au 04.02.2027"))
		frappe.db.commit()
		status, out = call("GET", f"scan/analyses/{aid}", as_user=self.me)
		self.assertEqual((status, out["state"], out["pages_read"]), (200, "ready", 2))
		o = out["result"]["obligation"]
		self.assertEqual((o["amount"]["value"], o["due_date"]["value"]), (108.10, "2027-02-04"))
		self.assertEqual(out["result"]["classification"]["destination"], "tempo")
		self.assertNotIn("text", out)
		# The lines of each picture, for the searchable PDF: on request, to the owner only.
		text = call("GET", f"scan/analyses/{aid}", query={"text": "1"}, as_user=self.me)[1]["text"]
		self.assertEqual([line["t"] for line in text[0]["lines"]], ["Facture", "Total à payer CHF 108.10"])
		self.assertEqual(text[1], None)  # the PDF page keeps its own text layer
		self.assertEqual(set(text[0]["lines"][0]), {"t", "x", "y", "w", "s"})
		self.assertEqual(
			call("GET", f"scan/analyses/{aid}", query={"text": "1"}, as_user=self.tempo_only)[0], 404
		)

	def test_a_pdf_without_text_layer_is_rendered_and_read_by_ocr(self):
		"""D-194: an image-only PDF's pages are rendered by the office worker, read by the OCR worker one job per
		page, and analysed in page order: a two-page bill gives one obligation."""
		from cloudy_core.storage import doctext

		aid = self._reading(["pdf"])
		blob = service._row(aid).pages[0]["blob"]
		key = uuid.uuid4().hex
		frappe.get_doc(
			{
				"doctype": "Cloudy Blob",
				"name": blob,
				"object_key": key,
				"user": self.me,
				"state": "committed",
				"size": 1000,
			}
		).db_insert()
		self._set_page(aid, 0, state="text")
		service.on_text("scan", f"{aid}:0", self.me, {"pages": [{"w": 1, "h": 1, "lines": []}]})
		self.assertEqual(service._row(aid).pages[0]["state"], "render")
		job = frappe.db.sql(
			f"select name, task, object_key from `{doctext.TABLE}` where app = 'scan' and subject = %s",
			f"{aid}:0",
			as_dict=True,
		)[0]
		self.assertEqual((job.task, job.object_key), ("docpages", key))
		# The office worker's claim: only workers that declare docpages get it.
		self.assertEqual([j for j in doctext.claim(now_datetime(), {"doctext"}) if j["job"] == job.name], [])
		claimed = [j for j in doctext.claim(now_datetime(), {"doctext", "docpages"}) if j["job"] == job.name]
		self.assertEqual(claimed[0]["task"], "docpages")
		doctext.done(job.name, {"rendered": 2})
		page = service._row(aid).pages[0]
		self.assertEqual((page["state"], page["render"], len(page["sub"])), ("ocr_pdf", job.name, 2))

		# Contract-2 OCR workers cannot read rendered pages; contract 3 gets one job per page.
		self.assertEqual([j for j in service.ocr_claim(contract=2) if aid in j["asset"]], [])
		jobs = [j for j in service.ocr_claim(limit=4, contract=3) if aid in j["asset"]]
		self.assertEqual(
			jobs,
			[
				{
					"asset": f"scan:{aid}:0:{j}",
					"key": key,
					"image": f".scanpages/{job.name}/page-{j + 1}.png",
					"task": "ocr",
					"contract": 3,
				}
				for j in (0, 1)
			],
		)
		self.assertEqual(
			[j for j in service.ocr_claim(limit=4, contract=3) if aid in j["asset"]], []
		)  # leased
		box = lambda y: [0.1, y, 0.9, y, 0.9, y + 0.03, 0.1, y + 0.03]  # noqa: E731
		# Page 2 arrives first: the order of the pages, not of the reports, is kept.
		self.assertTrue(
			service.ocr_report(
				{
					"asset": f"scan:{aid}:0:1",
					"lines": [
						{"text": "Total à payer CHF 486.40", "score": 0.95, "box": box(0.2)},
						{"text": "Payable jusqu'au 28.02.2027", "score": 0.94, "box": box(0.3)},
					],
				}
			)
		)
		self.assertEqual(call("GET", f"scan/analyses/{aid}", as_user=self.me)[1]["state"], "reading")
		self.assertTrue(
			service.ocr_report(
				{
					"asset": f"scan:{aid}:0:0",
					"lines": [
						{"text": "FACTURE", "score": 0.98, "box": box(0.05)},
						{"text": "Assurance Exemple SA", "score": 0.97, "box": box(0.1)},
					],
				}
			)
		)
		frappe.db.commit()
		status, out = call("GET", f"scan/analyses/{aid}", as_user=self.me)
		self.assertEqual((status, out["state"], out["pages_read"]), (200, "ready", 1))
		o = out["result"]["obligation"]
		self.assertEqual((o["amount"]["value"], o["due_date"]["value"]), (486.40, "2027-02-28"))
		self.assertEqual(out["result"]["classification"]["destination"], "tempo")
		# The joined text is not kept page by page once read.
		self.assertIsNone(service._cache_get(aid, "p0.0"))
		frappe.db.delete("Cloudy Blob", blob)

	def test_a_rendered_page_that_fails_is_left_out(self):
		aid = self._reading(["pdf"])
		self._set_page(
			aid,
			0,
			state="ocr_pdf",
			render=uid(),
			sub=[{"s": "leased", "tries": 3}, {"s": "leased", "tries": 1}],
		)
		box = [0.1, 0.1, 0.9, 0.1, 0.9, 0.13, 0.1, 0.13]
		service.ocr_report({"asset": f"scan:{aid}:0:0", "error": "damaged", "permanent": True})
		service.ocr_report(
			{
				"asset": f"scan:{aid}:0:1",
				"lines": [{"text": "Rendez-vous le 19 janvier 2027", "score": 0.9, "box": box}],
			}
		)
		frappe.db.commit()
		out = call("GET", f"scan/analyses/{aid}", as_user=self.me)[1]
		self.assertEqual((out["state"], out["pages_read"]), ("ready", 1))
		# A report for a page index the PDF does not have, or twice for the same page, is refused.
		self.assertFalse(service.ocr_report({"asset": f"scan:{aid}:0:5", "lines": []}))

	def test_a_pdf_that_cannot_be_rendered_finishes_without_text(self):
		aid = self._reading(["pdf"])
		self._set_page(aid, 0, state="render")
		service.on_pages("scan", f"{aid}:0", self.me, None)
		frappe.db.commit()
		out = call("GET", f"scan/analyses/{aid}", as_user=self.me)[1]
		self.assertEqual((out["state"], out["result"]["unread_pages"]), ("ready", 1))

	def test_pages_without_text_and_failures_still_finish(self):
		aid = self._reading(["pdf"])
		self._set_page(aid, 0, state="text")
		service.on_text("scan", f"{aid}:0", self.me, {"pages": [{"w": 1, "h": 1, "lines": []}]})
		frappe.db.commit()
		out = call("GET", f"scan/analyses/{aid}", as_user=self.me)[1]
		self.assertEqual(
			(out["state"], out["result"]["unread_pages"], out["result"]["empty"]), ("ready", 1, True)
		)

	def test_ocr_failure_is_retried_then_given_up(self):
		aid = self._reading(["image"])
		self._set_page(aid, 0, state="ocr_leased", tries=1)
		service.ocr_report({"asset": f"scan:{aid}:0", "error": "busy", "permanent": False})
		self.assertEqual(service._row(aid).pages[0]["state"], "ocr")
		self._set_page(aid, 0, state="ocr_leased", tries=3)
		service.ocr_report({"asset": f"scan:{aid}:0", "error": "busy", "permanent": False})
		self.assertEqual(service._row(aid).state, "ready")

	def test_ocr_jobs_wait_for_the_preview(self):
		aid = self._reading(["image"])
		self._set_page(aid, 0, state="ocr")
		blob = service._row(aid).pages[0]["blob"]
		key = uuid.uuid7().hex if hasattr(uuid, "uuid7") else uuid.uuid4().hex
		frappe.get_doc(
			{
				"doctype": "Cloudy Media Item",
				"name": blob,
				"object_key": key,
				"kind": "image",
				"content_type": "image/jpeg",
				"state": "pending",
				"attempts": 0,
			}
		).db_insert()
		self.assertEqual([j for j in service.ocr_claim() if aid in j["asset"]], [])
		frappe.db.set_value("Cloudy Media Item", blob, {"state": "ready", "variants": "thumb,preview"})
		jobs = [j for j in service.ocr_claim() if aid in j["asset"]]
		self.assertEqual(jobs, [{"asset": f"scan:{aid}:0", "key": key, "task": "ocr", "contract": 1}])
		self.assertEqual([j for j in service.ocr_claim() if aid in j["asset"]], [])  # leased
		frappe.db.delete("Cloudy Media Item", blob)

	def test_slow_reading_is_given_up_and_the_person_fills_in(self):
		aid = self._reading(["image"])
		self._set_page(aid, 0, state="ocr")
		frappe.db.sql(
			f"update `{service.TABLE}` set created = %s where name = %s",
			(add_to_date(now_datetime(), minutes=-(service.READ_MINUTES + 1)), aid),
		)
		frappe.db.commit()
		out = call("GET", f"scan/analyses/{aid}", as_user=self.me)[1]
		self.assertEqual((out["state"], out["result"]["unread_pages"]), ("ready", 1))

	def test_expiry_ends_the_analysis_and_its_result(self):
		_, out = self.analyse(text=layout(*CARD))
		aid = out["analysis"]["id"]
		frappe.db.sql(
			f"update `{service.TABLE}` set expires = %s where name = %s",
			(add_to_date(now_datetime(), minutes=-1), aid),
		)
		service.expire()
		self.assertFalse(frappe.db.sql(f"select 1 from `{service.TABLE}` where name = %s", aid))
		self.assertIsNone(service._cache_get(aid, "result"))

	# --- settings -----------------------------------------------------------------------------------

	def test_settings(self):
		status, p = call("GET", "scan/settings", as_user=self.me)
		self.assertEqual((status, p["drive"], p["save_original"]), (200, True, True))
		status, p = call("PUT", "scan/settings", {"save_original": False}, as_user=self.me)
		self.assertEqual((status, p["save_original"]), (200, False))
		status, p = call("PUT", "scan/settings", {"agenda_folder": uid()}, as_user=self.me)
		self.assertEqual(status, 404)
		status, p = call("GET", "scan/settings", as_user=self.tempo_only)
		self.assertEqual((p["drive"], p["save_original"], p["agenda_folder"]), (False, False, None))
		self.assertEqual(call("GET", "scan/settings", as_user=self.lens_only)[0], 403)
		self.assertEqual(json.loads(json.dumps(p))["tempo_folder"], None)
