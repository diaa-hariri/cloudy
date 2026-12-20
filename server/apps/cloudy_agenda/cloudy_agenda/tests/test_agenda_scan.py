"""Agenda and Smart Scan (D-192): drafts, the same document saved twice. Synthetic data only."""

import datetime as dt
import uuid

import frappe
from cloudy_core import apps, reminders
from cloudy_core.docintel import service
from cloudy_core.identity import accounts
from cloudy_core.tests.utils import call, cleanup, make_user, purge_test_app_data
from frappe.tests import IntegrationTestCase

ZONE = "Europe/Zurich"
CARD = {
	"pages": [
		{
			"w": 300,
			"h": 200,
			"lines": [{"t": "Rendez-vous", "y": 10}, {"t": "Mardi 19 janvier 2027 à 14h30", "y": 30}],
		}
	]
}


def uid() -> str:
	return str(uuid.uuid4())


class TestAgendaScan(IntegrationTestCase):
	def setUp(self):
		self.was_on = apps.enabled("agenda")
		apps.set_enabled("Administrator", "agenda", True)
		self.me = make_user("asme", apps=("agenda",))
		self.partner = make_user("aspartner", apps=("agenda",))
		frappe.db.commit()

	def tearDown(self):
		frappe.db.rollback()
		for u in (self.me, self.partner):
			service.purge_user(u)
		frappe.db.commit()
		apps.set_enabled("Administrator", "agenda", self.was_on)
		purge_test_app_data()
		cleanup()

	def post(self, body, user=None):
		return call(
			"POST", "agenda/events", {"id": uid(), "time_zone": ZONE, **body}, as_user=user or self.me
		)

	def test_draft_without_date_or_title(self):
		status, out = self.post({"draft": True, "title": "", "location": "Cabinet Test"})
		self.assertEqual(status, 201, out)
		e = out["event"]
		self.assertEqual((e["draft"], e["start_at"], e["start_local"], e["title"]), (True, None, None, ""))
		self.assertEqual(reminders_of(e["id"]), 0)
		# Drafts stay out of the calendar and upcoming lists, and are listed apart.
		self.assertNotIn(
			e["id"], [x["id"] for x in call("GET", "agenda/upcoming", as_user=self.me)[1]["events"]]
		)
		drafts = call("GET", "agenda/drafts", as_user=self.me)[1]["events"]
		self.assertEqual([d["id"] for d in drafts], [e["id"]])
		self.assertEqual(call("GET", "agenda/drafts", as_user=self.partner)[1]["events"], [])

	def test_draft_with_a_date_has_no_reminders_or_conflicts(self):
		_, busy = self.post(
			{"title": "Busy", "start_local": "2027-01-19T14:00", "end_local": "2027-01-19T16:00"}
		)
		status, out = self.post(
			{"draft": True, "title": "Dentist", "start_local": "2027-01-19T14:30", "reminders": [60]}
		)
		self.assertEqual(status, 201, out)
		self.assertEqual(out["conflicts"], [])
		self.assertEqual(reminders_of(out["event"]["id"]), 0)
		status, out = call(
			"GET",
			"agenda/conflicts",
			query={"start_local": "2027-01-19T15:00", "time_zone": ZONE},
			as_user=self.me,
		)
		self.assertEqual([c["id"] for c in out["conflicts"]], [busy["event"]["id"]])

	def test_completing_a_draft(self):
		_, out = self.post({"draft": True, "title": "", "reminders": [60]})
		eid = out["event"]["id"]
		status, err = call("PATCH", f"agenda/events/{eid}", {"draft": False}, as_user=self.me)
		self.assertEqual((status, err["code"]), (400, "validation_error"))  # a title is missing
		status, err = call(
			"PATCH", f"agenda/events/{eid}", {"draft": False, "title": "Dentist"}, as_user=self.me
		)
		self.assertEqual((status, err["code"]), (400, "validation_error"))  # and a date
		people = [{"id": accounts.get_account(self.partner).name}]
		status, err = call("PATCH", f"agenda/events/{eid}", {"people": people}, as_user=self.me)
		self.assertEqual(status, 400)  # nobody else until it is complete
		status, out = call(
			"PATCH",
			f"agenda/events/{eid}",
			{"draft": False, "title": "Dentist", "start_local": "2027-01-19T14:30", "people": people},
			as_user=self.me,
		)
		self.assertEqual(status, 200, out)
		e = out["event"]
		self.assertEqual(
			(e["draft"], e["start_local"], e["end_local"]), (False, "2027-01-19T14:30", "2027-01-19T15:30")
		)
		self.assertEqual(reminders_of(eid), 2)  # the creator and the partner
		status, err = call("PATCH", f"agenda/events/{eid}", {"draft": True}, as_user=self.me)
		self.assertEqual((status, err["code"]), (409, "not_a_draft"))

	def test_a_complete_appointment_still_needs_title_and_time(self):
		self.assertEqual(self.post({"title": ""})[0], 400)
		self.assertEqual(self.post({"title": "Dentist"})[0], 400)

	def test_the_same_document_saved_twice_is_reported(self):
		status, scan = call(
			"POST",
			"scan/analyses",
			{"id": uid(), "source": "agenda", "today": "2027-01-10", "text": CARD},
			as_user=self.me,
		)
		self.assertEqual(status, 201, scan)
		aid = scan["analysis"]["id"]
		self.assertEqual(scan["analysis"]["duplicates"], [])
		_, saved = self.post({"title": "Rendez-vous", "start_local": "2027-01-19T14:30", "scan": aid})
		again = call(
			"POST",
			"scan/analyses",
			{"id": uid(), "source": "agenda", "today": "2027-01-10", "text": CARD},
			as_user=self.me,
		)[1]["analysis"]
		self.assertEqual(
			[(d["app"], d["id"]) for d in again["duplicates"]], [("agenda", saved["event"]["id"])]
		)
		# Someone else scanning the same card sees nothing of it.
		other = call(
			"POST",
			"scan/analyses",
			{"id": uid(), "source": "agenda", "today": "2027-01-10", "text": CARD},
			as_user=self.partner,
		)[1]["analysis"]
		self.assertEqual(other["duplicates"], [])
		# Another person's analysis id gives no fingerprint.
		_, foreign = self.post({"title": "X", "start_local": "2027-01-19T14:30", "scan": other["id"]})
		row = frappe.db.sql("select scan_fp from agenda_event where id = %s", foreign["event"]["id"])[0][0]
		self.assertIsNone(row)

	def test_unavailable_document_cannot_be_linked(self):
		status, err = self.post({"title": "X", "start_local": "2027-01-19T14:30", "document": uid()})
		self.assertEqual((status, err["code"]), (404, "document_unavailable"))


class TestScanCreatesAppointments(IntegrationTestCase):
	"""D-195: a clear card creates its appointments at once, once, for the person it names when they can use Agenda."""

	def setUp(self):
		self.was_on = apps.enabled("agenda")
		apps.set_enabled("Administrator", "agenda", True)
		self.me = make_user("ascme", apps=("agenda",))
		self.child = make_user("ascchild", apps=("agenda",))  # "Test ascchild"
		frappe.db.set_value("User", self.me, "language", "fr")  # titles follow the interface language
		self.today = dt.date.today()
		frappe.db.commit()

	def tearDown(self):
		frappe.db.rollback()
		for u in (self.me, self.child):
			service.purge_user(u)
		frappe.db.commit()
		apps.set_enabled("Administrator", "agenda", self.was_on)
		purge_test_app_data()
		cleanup()

	def days(self, n: int) -> dt.date:
		return self.today + dt.timedelta(days=n)

	def card(self, name="Test ascchild", first=20, second=34, user=None, lang=None):
		fmt = lambda d: d.strftime("%d.%m.%Y")  # noqa: E731
		lines = [
			"CABINET DENTAIRE DU LAC",
			"Rue des Tilleuls 12",
			"1260 Nyon",
			name,
			"Vos prochains rendez-vous:",
			"Dr Claire Modèle:",
			f"{fmt(self.days(first))} 13 h 30",
			f"{fmt(self.days(second))} 13 h 00",
		]
		text = {
			"pages": [
				{"w": 300, "h": 200, "lines": [{"t": t, "y": 10 + 12 * i} for i, t in enumerate(lines)]}
			]
		}
		status, out = call(
			"POST",
			"scan/analyses",
			{
				"id": uid(),
				"source": "agenda",
				"today": self.today.isoformat(),
				"text": text,
				**({"lang": lang} if lang else {}),
			},
			as_user=user or self.me,
		)
		self.assertEqual(status, 201, out)
		return out["analysis"]

	def create(self, analysis, user=None, **extra):
		return call(
			"POST",
			"agenda/scan-appointments",
			{"scan": analysis["id"], "time_zone": ZONE, **extra},
			as_user=user or self.me,
		)

	def test_two_appointments_for_the_person_named(self):
		a = self.card()
		auto = a["result"]["appointment"]["auto"]
		self.assertEqual(auto["ready"], [0, 1])
		self.assertEqual(auto["assignee"]["id"], account_id(self.child))
		status, out = self.create(a)
		self.assertEqual(status, 201, out)
		self.assertEqual(len(out["created"]), 2)
		self.assertEqual(out["concerns"], account_id(self.child))
		starts = sorted(e["start_local"][:16] for e in out["created"])
		self.assertEqual(starts, [f"{self.days(20)}T13:30", f"{self.days(34)}T13:00"])
		for e in out["created"]:
			self.assertEqual(
				e["title"], "Rendez-vous chez le dentiste - Test"
			)  # the given name of the account
			self.assertEqual(e["role"], "owner")  # the scanner owns and manages it
			self.assertEqual([p["id"] for p in e["people"]], [account_id(self.child)])
			self.assertTrue(e["location"].startswith("Cabinet Dentaire du Lac"))
			self.assertIn("Dr Claire Modèle", e["notes"])
			self.assertEqual(
				e["end_local"][11:16], {"13:30": "14:30", "13:00": "14:00"}[e["start_local"][11:16]]
			)
			self.assertEqual(reminders_of(e["id"]), 2)  # the scanner and the person concerned
		# The person concerned sees both in their agenda.
		theirs = {e["id"] for e in call("GET", "agenda/upcoming", as_user=self.child)[1]["events"]}
		self.assertEqual(theirs, {e["id"] for e in out["created"]})

	def test_retry_and_second_scan_never_duplicate(self):
		a = self.card()
		first = self.create(a)[1]["created"]
		again = self.create(a)[1]
		self.assertEqual(
			(again["created"], {e["id"] for e in again["existing"]}), ([], {e["id"] for e in first})
		)
		b = self.card()  # the same card scanned again
		self.assertEqual({d["id"] for d in b["duplicates"]}, {e["id"] for e in first})
		self.assertEqual(self.create(b)[1]["created"], [])
		count = frappe.db.sql(
			"select count(*) from agenda_event where owner_user = %s and deleted = 0", self.me
		)
		self.assertEqual(count[0][0], 2)
		# Undo (delete), then the same request again restores it rather than making another.
		call("DELETE", f"agenda/events/{first[0]['id']}", as_user=self.me)
		self.assertEqual([e["id"] for e in self.create(a)[1]["created"]], [first[0]["id"]])

	def test_person_without_agenda_or_inactive_falls_back_to_the_scanner(self):
		a = self.card()
		accounts.set_access(self.child, apps={"agenda": False})  # lost access between reading and saving
		status, out = self.create(a)
		self.assertEqual(status, 201, out)
		self.assertIsNone(out["concerns"])
		self.assertTrue(all(e["people"] == [] for e in out["created"]))
		self.assertTrue(
			all(e["title"].endswith("- Test") for e in out["created"])
		)  # the name stays in the title
		accounts.set_access(self.child, apps={"agenda": True})
		accounts.set_enabled(self.child, False)
		b = self.card(name="Test ascchild", first=40, second=41)
		self.assertIsNone(
			b["result"]["appointment"]["auto"]["assignee"]
		)  # an inactive account is never matched
		self.assertEqual(
			b["result"]["appointment"]["title"]["value"], "Rendez-vous chez le dentiste - Test ascchild"
		)

	def test_nobody_named_and_unknown_name(self):
		a = self.card(name="Noa Inconnue")
		out = self.create(a)[1]
		self.assertTrue(all(e["people"] == [] for e in out["created"]))
		self.assertEqual(
			{e["title"] for e in out["created"]}, {"Rendez-vous chez le dentiste - Noa Inconnue"}
		)

	def test_only_clear_appointments_and_only_the_owner(self):
		a = self.card(first=-3, second=10)  # the first one has passed
		auto = a["result"]["appointment"]["auto"]
		self.assertEqual((auto["ready"], auto["review"]), ([1], [0]))
		status, err = self.create(a, items=[0])
		self.assertEqual((status, err["code"]), (400, "validation_error"))
		self.assertEqual(len(self.create(a)[1]["created"]), 1)
		status, err = self.create(a, user=self.child)  # someone else's analysis
		self.assertEqual(status, 404, err)

	def test_past_appointments_reviewed_one_then_all_without_reminders(self):
		a = self.card(
			first=-32, second=-18
		)  # a card scanned after both appointments (acceptance, 2026-12-20)
		auto = a["result"]["appointment"]["auto"]
		self.assertEqual(
			(auto["ready"], auto["review"]), ([], [0, 1])
		)  # past: reviewed, never created at once
		self.assertEqual(self.create(a)[1]["created"], [])
		status, out = self.create(a, reviewed=[{"item": 0}], reminders=[60])
		self.assertEqual(status, 201, out)
		(one,) = out["created"]
		self.assertEqual(one["start_local"][:16], f"{self.days(-32)}T13:30")  # exactly as printed
		self.assertEqual(reminders_of(one["id"]), 0)  # nothing to remind for an appointment already past
		out = self.create(a, reviewed=[{"item": 0}, {"item": 1}], reminders=[60])[1]
		self.assertEqual([e["id"] for e in out["existing"]], [one["id"]])
		self.assertEqual([e["start_local"][:16] for e in out["created"]], [f"{self.days(-18)}T13:00"])
		count = frappe.db.sql(
			"select count(*) from agenda_event where owner_user = %s and deleted = 0", self.me
		)
		self.assertEqual(count[0][0], 2)

	def test_reviewed_corrections_are_kept_and_ids_stay(self):
		a = self.card()
		fix = {
			"item": 1,
			"date": self.days(35).isoformat(),
			"start": "15:15",
			"end": "16:00",
			"title": "Contrôle annuel",
			"location": "Cabinet Exemple, Rue Exemple 1, 1000 Lausanne",
			"people": [],
		}
		status, out = self.create(a, reviewed=[fix])
		self.assertEqual(status, 201, out)
		(e,) = out["created"]
		self.assertEqual(
			(e["start_local"][:16], e["end_local"][:16], e["title"], e["location"], e["people"]),
			(
				f"{self.days(35)}T15:15",
				f"{self.days(35)}T16:00",
				"Contrôle annuel",
				"Cabinet Exemple, Rue Exemple 1, 1000 Lausanne",
				[],
			),
		)
		# The same item is the same appointment: clear creation, a retry and Undo then saving again never add one.
		self.assertEqual([x["id"] for x in self.create(a, items=[1])[1]["existing"]], [e["id"]])
		call("DELETE", f"agenda/events/{e['id']}", as_user=self.me)
		self.assertEqual([x["id"] for x in self.create(a, reviewed=[fix])[1]["created"]], [e["id"]])

	def test_reviewed_people_are_checked_like_in_the_form(self):
		a = self.card()
		outsider = make_user("ascoutsider", apps=("drive",))  # no Agenda
		frappe.db.commit()
		status, err = self.create(a, reviewed=[{"item": 0, "people": [account_id(outsider)]}])
		self.assertEqual((status, err["code"]), (409, "not_eligible"))
		self.assertEqual(
			frappe.db.sql("select count(*) from agenda_event where owner_user = %s", self.me)[0][0], 0
		)  # all or none
		status, out = self.create(a, reviewed=[{"item": 0}, {"item": 1, "people": []}])
		self.assertEqual(status, 201, out)
		people = {e["start_local"][11:16]: [p["id"] for p in e["people"]] for e in out["created"]}
		self.assertEqual(people, {"13:30": [account_id(self.child)], "13:00": []})
		service.purge_user(outsider)

	def test_review_requests_are_validated(self):
		a = self.card()
		for body in (
			{"reviewed": [{"item": 0}, {"item": 0}]},
			{"reviewed": [{"item": 5}]},
			{"reviewed": [{"item": 0}], "items": [0]},
			{"reviewed": [{"item": 0, "title": ""}]},
			{"reviewed": [{"item": 0, "start": "1330"}]},
		):
			with self.subTest(body=body):
				status, err = self.create(a, **body)
				self.assertEqual((status, err["code"]), (400, "validation_error"))

	def test_titles_follow_the_language_the_client_shows(self):
		a = self.card(lang="en")  # the account says French; the iPhone shows English
		self.assertEqual(a["result"]["appointment"]["title"]["value"], "Dentist appointment - Test")
		a = self.card(lang="ar", first=50, second=51)
		self.assertEqual(a["result"]["appointment"]["title"]["value"], "موعد طبيب الأسنان - Test")

	def test_editing_keeps_people_already_concerned(self):
		_, saved = call(
			"POST",
			"agenda/events",
			{
				"id": uid(),
				"time_zone": ZONE,
				"title": "Rendez-vous",
				"start_local": f"{self.days(5)}T10:00",
				"people": [{"id": account_id(self.child), "role": "viewer"}],
			},
			as_user=self.me,
		)
		eid = saved["event"]["id"]
		# They lost Agenda: the appointment can still be edited, and they stay concerned.
		accounts.set_access(self.child, apps={"agenda": False})
		people = saved["event"]["people"]
		status, out = call(
			"PATCH",
			f"agenda/events/{eid}",
			{"title": "Rendez-vous 2", "people": [{"id": p["id"], "role": p["role"]} for p in people]},
			as_user=self.me,
		)
		self.assertEqual(status, 200, out)
		self.assertEqual([p["id"] for p in out["event"]["people"]], [account_id(self.child)])
		# Deactivated, they are not shown; a change of the list never removes them unseen.
		accounts.set_enabled(self.child, False)
		status, out = call("PATCH", f"agenda/events/{eid}", {"people": []}, as_user=self.me)
		self.assertEqual(status, 200, out)
		shares = frappe.db.sql(
			"select user from cloudy_share where app = 'agenda' and item = %s", eid, pluck=True
		)
		self.assertEqual(shares, [self.child])

	def test_new_and_changed_accounts_in_the_people_list(self):
		people = lambda: {p["id"] for p in call("GET", "agenda/people", as_user=self.me)[1]["people"]}  # noqa: E731
		late = make_user("asclate", apps=("drive",))
		self.assertNotIn(account_id(late), people())
		accounts.set_access(late, apps={"agenda": True})  # granted later: listed at once
		self.assertIn(account_id(late), people())
		accounts.set_enabled(late, False)  # deactivated: left out of new choices
		self.assertNotIn(account_id(late), people())


def account_id(user: str) -> str:
	return accounts.get_account(user).name


def reminders_of(item: str) -> int:
	return frappe.db.sql(
		f"select count(*) from `{reminders.TABLE}` where app = 'agenda' and item = %s", item
	)[0][0]
