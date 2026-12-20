import datetime as dt
import uuid

import frappe
from cloudy_core import apps, reminders
from cloudy_core.identity import accounts
from cloudy_core.tests.utils import call, cleanup, make_user, purge_test_app_data
from frappe.tests import IntegrationTestCase

from cloudy_tempo import tempo

ZONE = "Europe/Zurich"
D = dt.date


def uid() -> str:
	return str(uuid.uuid4())


def account_id(user: str) -> str:
	return accounts.get_account(user).name


def dates(anchor, freq, interval=1, until=None, n=6):
	row = {"anchor": anchor, "freq": freq, "interval": interval, "until": until}
	out, cur = [], tempo.next_after(row, None)
	while cur and len(out) < n:
		out.append(cur)
		cur = tempo.next_after(row, cur)
	return out


class TestCalendarRules(IntegrationTestCase):
	def test_month_ends_leap_years_intervals_and_end(self):
		self.assertEqual(
			dates(D(2027, 1, 31), "monthly", n=4),
			[D(2027, 1, 31), D(2027, 2, 28), D(2027, 3, 31), D(2027, 4, 30)],
		)
		self.assertEqual(
			dates(D(2028, 1, 30), "monthly", n=3), [D(2028, 1, 30), D(2028, 2, 29), D(2028, 3, 30)]
		)
		self.assertEqual(
			dates(D(2028, 2, 29), "yearly", n=3), [D(2028, 2, 29), D(2029, 2, 28), D(2030, 2, 28)]
		)
		self.assertEqual(dates(D(2028, 2, 29), "yearly", n=5)[-1], D(2032, 2, 29))
		self.assertEqual(
			dates(D(2027, 1, 15), "monthly", 3, n=3), [D(2027, 1, 15), D(2027, 4, 15), D(2027, 7, 15)]
		)
		self.assertEqual(
			dates(D(2027, 3, 1), "weekly", 2, n=3), [D(2027, 3, 1), D(2027, 3, 15), D(2027, 3, 29)]
		)
		self.assertEqual(
			dates(D(2027, 3, 1), "daily", until=D(2027, 3, 3)), [D(2027, 3, 1), D(2027, 3, 2), D(2027, 3, 3)]
		)
		self.assertEqual(dates(D(2027, 3, 1), None), [D(2027, 3, 1)])


class TestTempo(IntegrationTestCase):
	def setUp(self):
		self.was_on = apps.enabled("tempo")
		apps.set_enabled("Administrator", "tempo", True)
		self.me = make_user("tme", apps=("tempo",))
		self.partner = make_user("tpartner", apps=("tempo",))
		self.viewer = make_user("tviewer", apps=("tempo",))
		frappe.db.commit()

	def tearDown(self):
		frappe.db.rollback()
		apps.set_enabled("Administrator", "tempo", self.was_on)
		purge_test_app_data()
		cleanup()

	def create(self, user=None, **fields):
		body = {"id": uid(), "title": "Home insurance", "time_zone": ZONE, **fields}
		status, item = call("POST", "tempo/items", body, as_user=user or self.me)
		self.assertEqual(status, 201, item)
		return item

	def test_paid_moves_to_next_year_with_history_and_undo(self):
		item = self.create(due="2027-12-21", repeat={"freq": "yearly"}, amount=312, currency="chf")
		self.assertEqual((item["occurrence"], item["amount"], item["currency"]), ("2027-12-21", 312, "CHF"))
		path = f"tempo/items/{item['id']}"
		for _ in range(2):  # the same request twice records it once
			status, item = call(
				"POST", f"{path}/complete", {"occurrence": "2027-12-21", "status": "paid"}, as_user=self.me
			)
			self.assertEqual(status, 200, item)
		self.assertEqual(item["occurrence"], "2028-12-21")
		self.assertEqual([(h["occurrence"], h["status"]) for h in item["history"]], [("2027-12-21", "paid")])
		status, body = call(
			"POST", f"{path}/complete", {"occurrence": "2029-12-21", "status": "paid"}, as_user=self.me
		)
		self.assertEqual((status, body["code"]), (409, "not_current"))
		status, item = call("POST", f"{path}/reopen", {"occurrence": "2027-12-21"}, as_user=self.me)
		self.assertEqual(status, 200, item)
		self.assertEqual((item["occurrence"], item["history"]), ("2027-12-21", []))

	def test_snooze_moves_one_occurrence_not_the_series(self):
		item = self.create(due="2027-04-30", repeat={"freq": "monthly"})
		path = f"tempo/items/{item['id']}"
		status, item = call(
			"POST", f"{path}/snooze", {"occurrence": "2027-04-30", "until": "2027-05-03"}, as_user=self.me
		)
		self.assertEqual(status, 200, item)
		self.assertEqual(
			(item["occurrence"], item["due"], item["snoozed"]), ("2027-04-30", "2027-05-03", True)
		)
		status, item = call(
			"POST", f"{path}/complete", {"occurrence": "2027-04-30", "status": "done"}, as_user=self.me
		)
		self.assertEqual(status, 200, item)
		self.assertEqual(
			(item["occurrence"], item["due"], item["snoozed"]), ("2027-05-30", "2027-05-30", False)
		)

	def test_overdue_stays_until_done_and_one_time_finishes(self):
		yesterday = (tempo.today_in(ZONE) - dt.timedelta(days=1)).isoformat()
		item = self.create(title="Call the garage", due=yesterday)
		self.assertEqual((item["days_left"], item["finished"]), (-1, False))
		self.assertEqual(call("GET", "tempo/items", as_user=self.me)[1]["items"][0]["days_left"], -1)
		status, item = call(
			"POST",
			f"tempo/items/{item['id']}/complete",
			{"occurrence": yesterday, "status": "done"},
			as_user=self.me,
		)
		self.assertEqual(status, 200, item)
		self.assertEqual((item["finished"], item["occurrence"]), (True, None))
		self.assertFalse(reminders.pending("tempo", item["id"]))

	def test_reminders_keep_their_hour_across_clock_changes(self):
		item = self.create(
			due="2027-03-30", remind_days=[3, 0], remind_time="09:00", repeat={"freq": "weekly"}
		)
		due = sorted(r.due_at for r in reminders.pending("tempo", item["id"]))
		# 27 March is still winter time (UTC+1), 30 March summer time (UTC+2): 09:00 both days.
		self.assertEqual(due, [dt.datetime(2027, 3, 27, 8, 0), dt.datetime(2027, 3, 30, 7, 0)])
		frappe.db.commit()
		self.assertEqual(reminders.run(dt.datetime(2027, 3, 27, 8, 1))["sent"], 1)
		self.assertEqual(reminders.run(dt.datetime(2027, 3, 27, 8, 2))["sent"], 0, "never twice")
		call(
			"POST",
			f"tempo/items/{item['id']}/complete",
			{"occurrence": "2027-03-30", "status": "done"},
			as_user=self.me,
		)
		frappe.db.commit()
		self.assertEqual(
			reminders.run(dt.datetime(2027, 3, 30, 7, 1))["sent"], 0, "completed: no reminder for it"
		)
		self.assertEqual(
			sorted(r.due_at for r in reminders.pending("tempo", item["id"])),
			[dt.datetime(2027, 4, 3, 7, 0), dt.datetime(2027, 4, 6, 7, 0)],
		)
		notes = frappe.get_all(
			"Cloudy Notification", {"user": self.me, "kind": "tempo.item.reminder"}, ["params"]
		)
		self.assertEqual(len(notes), 1)

	def test_sharing_roles(self):
		item = self.create(due="2027-06-01", repeat={"freq": "monthly"}, amount=49.9, currency="CHF")
		path = f"tempo/items/{item['id']}"
		self.assertEqual(
			call("PUT", f"{path}/members/{account_id(self.partner)}", {"role": "editor"}, as_user=self.me)[0],
			200,
		)
		self.assertEqual(
			call("PUT", f"{path}/members/{account_id(self.viewer)}", {"role": "viewer"}, as_user=self.me)[0],
			200,
		)
		self.assertTrue(
			frappe.db.exists("Cloudy Notification", {"user": self.partner, "kind": "tempo.item.shared"})
		)
		self.assertEqual(
			{r.user for r in reminders.pending("tempo", item["id"])}, {self.me, self.partner, self.viewer}
		)
		status, body = call(
			"POST", f"{path}/complete", {"occurrence": "2027-06-01", "status": "paid"}, as_user=self.viewer
		)
		self.assertEqual((status, body["code"]), (403, "read_only"))
		status, body = call(
			"POST", f"{path}/complete", {"occurrence": "2027-06-01", "status": "paid"}, as_user=self.partner
		)
		self.assertEqual(status, 200, body)
		self.assertEqual(body["last"]["by"]["id"], account_id(self.partner))
		self.assertEqual(
			call("DELETE", f"{path}/members/{account_id(self.viewer)}", as_user=self.viewer)[0], 204
		)
		self.assertEqual(call("GET", path, as_user=self.viewer)[0], 404)

	def test_account_deletion(self):
		item = self.create(due="2027-06-01")
		tempo.purge_account(self.me)
		frappe.db.commit()
		self.assertFalse(frappe.db.sql("select 1 from tempo_item where id = %s", item["id"]))
		self.assertFalse(reminders.pending("tempo", item["id"]))


class TestTempoQueuedReplay(TestTempo):
	"""Queued offline changes (complete, snooze, edit, delete) sent after the app is turned off or the share
	revoked are refused and change nothing: no occurrence recorded, no reminder moved."""

	def shared(self):
		item = self.create(due="2027-06-01", repeat={"freq": "monthly"}, amount=49.9, currency="CHF")
		path = f"tempo/items/{item['id']}"
		self.assertEqual(
			call("PUT", f"{path}/members/{account_id(self.partner)}", {"role": "editor"}, as_user=self.me)[0],
			200,
		)
		frappe.db.commit()
		return item["id"]

	def replay(self, item_id, codes=None):
		path = f"tempo/items/{item_id}"
		row = lambda: (  # noqa: E731
			frappe.db.sql(f"select title, deleted, seq from `{tempo.ITEMS}` where id = %s", item_id),
			frappe.db.sql(f"select count(*) from `{tempo.OCCURRENCES}` where item = %s", item_id),
		)
		before = row()
		for method, sub, body in (
			("POST", "/complete", {"occurrence": "2027-06-01", "status": "paid"}),
			("POST", "/snooze", {"occurrence": "2027-06-01", "until": "2027-06-05"}),
			("POST", "/reopen", {"occurrence": "2027-06-01"}),
			("PATCH", "", {"title": "Changed"}),
			("DELETE", "", None),
		):
			status, answer = call(method, path + sub, body, as_user=self.partner)
			self.assertIn(status, (403, 404), f"{method} {sub} accepted: {answer}")
			if codes:
				self.assertIn(answer.get("code"), codes)
		self.assertEqual(row(), before)

	def test_replay_after_the_app_is_turned_off(self):
		item_id = self.shared()
		apps.set_enabled("Administrator", "tempo", False)
		frappe.db.commit()
		self.replay(item_id, {"app_disabled"})

	def test_replay_after_the_share_is_revoked(self):
		item_id = self.shared()
		self.assertEqual(
			call("DELETE", f"tempo/items/{item_id}/members/{account_id(self.partner)}", as_user=self.me)[0],
			204,
		)
		frappe.db.commit()
		self.replay(item_id)

	def test_replay_after_the_account_loses_the_app(self):
		item_id = self.shared()
		accounts.set_access(self.partner, apps={"tempo": False})
		frappe.db.commit()
		self.replay(item_id)
