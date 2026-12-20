"""Tempo and Smart Scan (D-192): drafts, nothing marked paid, the same document saved twice. Synthetic data only."""

import uuid

import frappe
from cloudy_core import apps, reminders
from cloudy_core.identity import accounts
from cloudy_core.tests.utils import call, cleanup, make_user, purge_test_app_data
from frappe.tests import IntegrationTestCase

ZONE = "Europe/Zurich"
INVOICE = {
	"pages": [
		{
			"w": 595,
			"h": 842,
			"lines": [
				{"t": "Électricité Test SA", "y": 10},
				{"t": "Facture", "y": 30},
				{"t": "Total à payer CHF 108.10", "y": 50},
				{"t": "Payable jusqu'au 04.02.2027", "y": 70},
			],
		}
	]
}


def uid() -> str:
	return str(uuid.uuid4())


def reminders_of(item: str) -> int:
	return frappe.db.sql(f"select count(*) from `{reminders.TABLE}` where app = 'tempo' and item = %s", item)[
		0
	][0]


class TestTempoScan(IntegrationTestCase):
	def setUp(self):
		self.was_on = apps.enabled("tempo")
		apps.set_enabled("Administrator", "tempo", True)
		self.me = make_user("tsme", apps=("tempo",))
		self.partner = make_user("tspartner", apps=("tempo",))
		frappe.db.commit()

	def tearDown(self):
		frappe.db.rollback()
		apps.set_enabled("Administrator", "tempo", self.was_on)
		purge_test_app_data()
		cleanup()

	def post(self, body, user=None):
		return call("POST", "tempo/items", {"id": uid(), "time_zone": ZONE, **body}, as_user=user or self.me)

	def test_draft_without_due_date(self):
		status, item = self.post({"draft": True, "title": "", "amount": 108.10, "currency": "CHF"})
		self.assertEqual(status, 201, item)
		self.assertEqual(
			(item["draft"], item["anchor"], item["due"], item["finished"]), (True, None, None, False)
		)
		self.assertEqual(reminders_of(item["id"]), 0)
		listed = [
			i
			for i in call("GET", "tempo/items", query={"drafts": "1"}, as_user=self.me)[1]["items"]
			if i["id"] == item["id"]
		]
		self.assertEqual(len(listed), 1)
		# Clients from before drafts (iPhone build 92 decodes `anchor` as a date) never receive one.
		plain = call("GET", "tempo/items", as_user=self.me)[1]["items"]
		self.assertEqual([i["id"] for i in plain if i["id"] == item["id"]], [])
		# A draft cannot be completed, paid, snoozed or shared.
		for path, body in (
			("complete", {"occurrence": "2027-02-04", "status": "paid"}),
			("snooze", {"occurrence": "2027-02-04", "until": "2027-02-10"}),
		):
			status, err = call("POST", f"tempo/items/{item['id']}/{path}", body, as_user=self.me)
			self.assertEqual(status, 409, (path, err))
		account = accounts.get_account(self.partner).name
		status, err = call(
			"PUT", f"tempo/items/{item['id']}/members/{account}", {"role": "viewer"}, as_user=self.me
		)
		self.assertEqual((status, err["code"]), (409, "draft"))

	def test_draft_with_due_date_has_no_reminders_until_completed(self):
		_, item = self.post({"draft": True, "title": "Facture", "due": "2027-02-04", "remind_days": [1]})
		self.assertEqual((item["due"], reminders_of(item["id"])), (None, 0))
		status, err = call(
			"PATCH", f"tempo/items/{item['id']}", {"draft": False, "title": ""}, as_user=self.me
		)
		self.assertEqual(status, 400)
		status, done = call("PATCH", f"tempo/items/{item['id']}", {"draft": False}, as_user=self.me)
		self.assertEqual(status, 200, done)
		self.assertEqual(
			(done["draft"], done["due"], done["last"]), (False, "2027-02-04", None)
		)  # never paid
		status, err = call("PATCH", f"tempo/items/{item['id']}", {"draft": True}, as_user=self.me)
		self.assertEqual((status, err["code"]), (409, "not_a_draft"))

	def test_completing_needs_a_due_date(self):
		_, item = self.post({"draft": True, "title": "Facture"})
		status, err = call("PATCH", f"tempo/items/{item['id']}", {"draft": False}, as_user=self.me)
		self.assertEqual((status, err["code"]), (400, "validation_error"))
		status, done = call(
			"PATCH", f"tempo/items/{item['id']}", {"draft": False, "due": "2027-02-04"}, as_user=self.me
		)
		self.assertEqual((status, done["due"]), (200, "2027-02-04"))

	def test_a_complete_reminder_still_needs_title_and_date(self):
		self.assertEqual(self.post({"title": "", "due": "2027-02-04"})[0], 400)
		self.assertEqual(self.post({"title": "Facture"})[0], 400)

	def test_the_same_document_saved_twice_is_reported(self):
		def scan(user):
			return call(
				"POST",
				"scan/analyses",
				{"id": uid(), "source": "tempo", "today": "2027-01-10", "text": INVOICE},
				as_user=user,
			)[1]["analysis"]

		first = scan(self.me)
		self.assertEqual(first["result"]["obligation"]["amount"]["value"], 108.10)
		_, item = self.post(
			{"title": "Électricité", "due": "2027-02-04", "amount": 108.10, "scan": first["id"]}
		)
		again = scan(self.me)
		self.assertEqual([(d["app"], d["id"]) for d in again["duplicates"]], [("tempo", item["id"])])
		self.assertEqual(scan(self.partner)["duplicates"], [])

	def test_unavailable_document_cannot_be_linked(self):
		status, err = self.post({"title": "X", "due": "2027-02-04", "document": uid()})
		self.assertEqual((status, err["code"]), (404, "document_unavailable"))
