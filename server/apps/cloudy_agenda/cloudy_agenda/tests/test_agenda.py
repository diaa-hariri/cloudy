import datetime as dt
import uuid

import frappe
from cloudy_core import apps, reminders
from cloudy_core.collab import utcnow
from cloudy_core.identity import accounts
from cloudy_core.tests.utils import call, cleanup, make_user, purge_test_app_data
from frappe.tests import IntegrationTestCase

from cloudy_agenda import agenda

ZONE = "Europe/Zurich"


def uid() -> str:
	return str(uuid.uuid4())


def account_id(user: str) -> str:
	return accounts.get_account(user).name


def wall(days: int, hour: int, minute: int = 0) -> str:
	"""A wall-clock time `days` from today in Zurich, as the client sends it."""
	from cloudy_core.timeutil import utc_to_wall

	today = utc_to_wall(utcnow(), ZONE).date()
	return dt.datetime.combine(today + dt.timedelta(days=days), dt.time(hour, minute)).isoformat(
		timespec="minutes"
	)


class TestAgenda(IntegrationTestCase):
	def setUp(self):
		self.was_on = apps.enabled("agenda")
		apps.set_enabled("Administrator", "agenda", True)
		self.me = make_user("ame", apps=("agenda",))
		self.partner = make_user("apartner", apps=("agenda",))
		self.child = make_user("achild", apps=("agenda",))
		self.outsider = make_user("aout", apps=("lens",))
		frappe.db.commit()

	def tearDown(self):
		frappe.db.rollback()
		apps.set_enabled("Administrator", "agenda", self.was_on)
		purge_test_app_data()
		cleanup()

	def create(self, user=None, **fields):
		body = {"id": uid(), "title": "Doctor", "time_zone": ZONE, "start_local": wall(3, 14), **fields}
		body = {k: v for k, v in body.items() if v is not None}
		status, saved = call("POST", "agenda/events", body, as_user=user or self.me)
		self.assertEqual(status, 201, saved)
		return saved

	def test_wall_clock_times_across_clock_changes(self):
		# Zurich, 2027: clocks go forward on 28 March (02:00 -> 03:00) and back on 31 October.
		before = self.create(start_local="2027-03-26T14:00")["event"]
		after = self.create(start_local="2027-03-29T14:00")["event"]
		self.assertEqual(
			(before["start_at"], after["start_at"]), ("2027-03-26T13:00:00Z", "2027-03-29T12:00:00Z")
		)
		self.assertEqual(
			(before["start_local"], after["start_local"]), ("2027-03-26T14:00", "2027-03-29T14:00")
		)
		self.assertEqual(after["end_local"], "2027-03-29T15:00", "one hour by default")
		gap = self.create(start_local="2027-03-28T02:30")["event"]
		self.assertEqual((gap["start_at"], gap["start_local"]), ("2027-03-28T01:30:00Z", "2027-03-28T03:30"))
		twice = self.create(start_local="2027-10-31T02:30")["event"]
		self.assertEqual(twice["start_at"], "2027-10-31T00:30:00Z", "a repeated hour is its first occurrence")
		day = self.create(all_day=True, start_date="2027-07-01", end_date="2027-07-02", start_local=None)[
			"event"
		]
		self.assertEqual((day["start_at"], day["end_at"]), ("2027-06-30T22:00:00Z", "2027-07-02T22:00:00Z"))
		status, body = call(
			"POST",
			"agenda/events",
			{"title": "x", "time_zone": "Mars/Olympus", "start_local": wall(1, 9)},
			as_user=self.me,
		)
		self.assertEqual((status, body["code"]), (400, "validation_error"))

	def test_views_people_roles_and_conflicts(self):
		saved = self.create(people=[{"id": account_id(self.child), "role": "viewer"}], location="Genève")
		event = saved["event"]
		self.assertEqual([p["id"] for p in event["people"]], [account_id(self.child)])
		self.assertTrue(
			frappe.db.exists("Cloudy Notification", {"user": self.child, "kind": "agenda.event.shared"})
		)
		start = dt.datetime.fromisoformat(event["start_at"])
		query = {
			"from": (start - dt.timedelta(days=1)).isoformat(),
			"to": (start + dt.timedelta(days=1)).isoformat(),
		}
		for user in (self.me, self.child):
			status, body = call("GET", "agenda/events", query=query, as_user=user)
			self.assertEqual(status, 200, body)
			self.assertEqual([e["id"] for e in body["events"]], [event["id"]])
		self.assertEqual(call("GET", "agenda/events", query=query, as_user=self.partner)[1]["events"], [])
		self.assertEqual(
			call("GET", "agenda/upcoming", as_user=self.child)[1]["events"][0]["id"], event["id"]
		)
		status, body = call("PATCH", f"agenda/events/{event['id']}", {"title": "Dentist"}, as_user=self.child)
		self.assertEqual((status, body["code"]), (403, "read_only"))
		status, body = call(
			"POST",
			"agenda/events",
			{
				"title": "x",
				"time_zone": ZONE,
				"start_local": wall(2, 9),
				"people": [{"id": account_id(self.outsider)}],
			},
			as_user=self.me,
		)
		self.assertEqual((status, body["code"]), (409, "not_eligible"))
		# The child already has something then: saved anyway, with the clash reported.
		clash = self.create(
			user=self.partner, start_local=wall(3, 14, 30), people=[{"id": account_id(self.child)}]
		)
		self.assertEqual([c["id"] for c in clash["conflicts"]], [event["id"]])
		self.assertIsNone(
			clash["conflicts"][0]["title"], "the partner cannot see the other appointment's title"
		)
		# Someone it concerns removes it from their own agenda only.
		self.assertEqual(call("DELETE", f"agenda/events/{event['id']}", as_user=self.child)[0], 204)
		self.assertEqual(call("GET", f"agenda/events/{event['id']}", as_user=self.child)[0], 404)
		self.assertEqual(call("GET", f"agenda/events/{event['id']}", as_user=self.me)[0], 200)

	def test_reminders_follow_edits_and_are_sent_once(self):
		event = self.create(people=[{"id": account_id(self.partner), "role": "editor"}])["event"]
		start = dt.datetime.fromisoformat(event["start_at"]).replace(tzinfo=None)
		rows = reminders.pending("agenda", event["id"])
		self.assertEqual(sorted(r.user for r in rows), sorted([self.me, self.partner]))
		self.assertEqual({r.due_at for r in rows}, {start - dt.timedelta(minutes=60)})
		# The partner (editor) moves it by an hour: the reminders move with it.
		status, body = call(
			"PATCH", f"agenda/events/{event['id']}", {"start_local": wall(3, 15)}, as_user=self.partner
		)
		self.assertEqual(status, 200, body)
		self.assertEqual(body["event"]["end_local"][-5:], "16:00", "the duration is kept")
		moved = start + dt.timedelta(hours=1)
		self.assertEqual(
			{r.due_at for r in reminders.pending("agenda", event["id"])}, {moved - dt.timedelta(minutes=60)}
		)
		frappe.db.commit()
		due = moved - dt.timedelta(minutes=59)
		self.assertEqual(reminders.run(due)["sent"], 2)
		self.assertEqual(reminders.run(due)["sent"], 0, "never twice")
		frappe.db.commit()
		self.assertEqual(
			frappe.db.count("Cloudy Notification", {"user": self.me, "kind": "agenda.event.reminder"}), 1
		)

	def test_catch_up_after_downtime(self):
		event = self.create(reminders=[1440, 60])["event"]
		start = dt.datetime.fromisoformat(event["start_at"]).replace(tzinfo=None)
		frappe.db.commit()
		# Down for a day and a half, back 30 minutes before the start: only the latest reminder goes.
		self.assertEqual(reminders.run(start - dt.timedelta(minutes=30)), {"sent": 1, "skipped": 1})
		late = self.create(start_local=wall(4, 10))["event"]
		frappe.db.commit()
		after = dt.datetime.fromisoformat(late["start_at"]).replace(tzinfo=None) + dt.timedelta(minutes=5)
		self.assertEqual(reminders.run(after)["sent"], 0, "a reminder after the start is dropped")

	def test_off_app_sends_nothing_and_undo_restores(self):
		event = self.create()["event"]
		start = dt.datetime.fromisoformat(event["start_at"]).replace(tzinfo=None)
		apps.set_enabled("Administrator", "agenda", False)
		frappe.db.commit()
		self.assertEqual(reminders.run(start - dt.timedelta(minutes=30))["sent"], 0)
		apps.set_enabled("Administrator", "agenda", True)
		frappe.db.commit()
		self.assertEqual(call("DELETE", f"agenda/events/{event['id']}", as_user=self.me)[0], 204)
		self.assertFalse(reminders.pending("agenda", event["id"]))
		body = {k: event[k] for k in ("id", "title", "time_zone", "start_local")}
		status, saved = call("POST", "agenda/events", body, as_user=self.me)
		self.assertEqual((status, saved["event"]["id"]), (201, event["id"]))
		self.assertTrue(reminders.pending("agenda", event["id"]))

	def test_account_deletion(self):
		event = self.create(people=[{"id": account_id(self.partner)}])["event"]
		agenda.purge_account(self.me)
		frappe.db.commit()
		self.assertEqual(call("GET", f"agenda/events/{event['id']}", as_user=self.partner)[0], 404)
		self.assertFalse(reminders.pending("agenda", event["id"]))


class TestAgendaQueuedReplay(TestAgenda):
	"""Queued offline changes sent after the app is turned off or the person removed are refused and change nothing."""

	def shared(self):
		event = self.create(people=[{"id": account_id(self.partner), "role": "editor"}])
		frappe.db.commit()
		return event["event"]["id"] if "event" in event else event["id"]

	def replay(self, event_id, codes=None):
		def row():
			return frappe.db.sql(f"select title, deleted, seq from `{agenda.EVENTS}` where id = %s", event_id)

		before = row()
		for method, path, body in (
			("PATCH", f"agenda/events/{event_id}", {"title": "Moved"}),
			("PATCH", f"agenda/events/{event_id}", {"start_local": wall(4, 9), "time_zone": ZONE}),
			("DELETE", f"agenda/events/{event_id}", None),
			("GET", f"agenda/events/{event_id}", None),
		):
			status, answer = call(method, path, body, as_user=self.partner)
			self.assertIn(status, (403, 404), f"{method} {path} accepted: {answer}")
			if codes:
				self.assertIn(answer.get("code"), codes)
		self.assertEqual(row(), before)

	def test_replay_after_the_app_is_turned_off(self):
		event_id = self.shared()
		apps.set_enabled("Administrator", "agenda", False)
		frappe.db.commit()
		self.replay(event_id, {"app_disabled"})

	def test_replay_after_the_person_is_removed(self):
		event_id = self.shared()
		status, body = call("PATCH", f"agenda/events/{event_id}", {"people": []}, as_user=self.me)
		self.assertEqual(status, 200, body)
		frappe.db.commit()
		self.replay(event_id)

	def test_replay_after_the_account_loses_the_app(self):
		event_id = self.shared()
		accounts.set_access(self.partner, apps={"agenda": False})
		frappe.db.commit()
		self.replay(event_id)


class TestAdministratorsView(IntegrationTestCase):
	"""D-201: administrators may see every appointment, read-only, only while the setting is on."""

	def setUp(self):
		from cloudy_core.identity import admin_policy

		self.was_on = apps.enabled("agenda")
		self.was_view = agenda.admin_view_setting()["admin_view"]
		self.was_policy = admin_policy.required()
		apps.set_enabled("Administrator", "agenda", True)
		admin_policy.set_required(True, via="operator")
		self.me = make_user("vme", apps=("agenda",))
		self.partner = make_user("vpartner", apps=("agenda",))
		self.admin = make_user("vadmin", apps=("agenda",), admin=True)  # two-factor enrolled
		self.unenrolled = make_user("vadmin2", apps=("agenda",), admin=True, two_factor=False)
		self.admin_no_agenda = make_user("vadmin3", apps=("lens",), admin=True)
		frappe.db.commit()

	def tearDown(self):
		from cloudy_core import audit
		from cloudy_core.identity import admin_policy

		frappe.db.rollback()
		agenda.set_admin_view("Administrator", self.was_view)
		admin_policy.set_required(self.was_policy, via="operator")
		audit.flush()
		frappe.db.commit()
		apps.set_enabled("Administrator", "agenda", self.was_on)
		purge_test_app_data()
		cleanup()

	def create(self, user, **fields):
		body = {"id": uid(), "title": "Dentist", "time_zone": ZONE, "start_local": wall(2, 10), **fields}
		status, saved = call("POST", "agenda/events", body, as_user=user)
		self.assertEqual(status, 201, saved)
		return saved["event"]

	def seen(self, user):
		return {e["id"]: e for e in call("GET", "agenda/upcoming", as_user=user)[1]["events"]}

	def switch(self, on: bool, user=None):
		status, body = call("PUT", "admin/agenda", {"admin_view": on}, as_user=user or self.admin)
		self.assertEqual(status, 200, body)
		return body

	def test_off_by_default_and_only_administrators_change_it(self):
		self.switch(False)
		self.assertEqual(call("GET", "admin/agenda", as_user=self.admin)[1]["admin_view"], False)
		for user in (self.me, self.unenrolled):
			self.assertEqual(call("GET", "admin/agenda", as_user=user)[0], 403)
			self.assertEqual(call("PUT", "admin/agenda", {"admin_view": True}, as_user=user)[0], 403)
		self.assertEqual(call("PUT", "admin/agenda", {"admin_view": "yes"}, as_user=self.admin)[0], 400)
		self.assertFalse(agenda.admin_view_setting()["admin_view"])

	def test_read_only_view_of_every_appointment_while_on(self):
		self.switch(False)
		mine = self.create(self.me, people=[{"id": account_id(self.partner), "role": "viewer"}])
		private = self.create(self.me, title="Private")
		draft = call(
			"POST",
			"agenda/events",
			{"id": uid(), "title": "Draft", "time_zone": ZONE, "draft": True},
			as_user=self.me,
		)[1]["event"]
		shares = {s["user"]: s["role"] for s in agenda.collab.shares("agenda", [mine["id"]])[mine["id"]]}
		pending = {(r.user, r.due_at) for r in reminders.pending("agenda", mine["id"])}

		# Off: as before.
		self.assertNotIn(private["id"], self.seen(self.admin))
		self.assertEqual(call("GET", f"agenda/events/{private['id']}", as_user=self.admin)[0], 404)

		on = self.switch(True)
		self.assertEqual((on["admin_view"], on["changed_by"]), (True, self.admin))
		from cloudy_core import audit

		audit.flush()
		logged = frappe.get_all(
			"Cloudy Audit Event",
			filters={"event": "agenda.admin_view_changed", "actor": self.admin},
			fields=["details"],
			order_by="creation desc",
			limit=1,
		)
		self.assertEqual(frappe.parse_json(logged[0].details), {"enabled": True, "previous": False})

		# On: every appointment, existing and new, read-only, with its owner named.
		later = self.create(self.partner, title="Later")
		seen = self.seen(self.admin)
		for e in (mine, private, later):
			self.assertIn(e["id"], seen)
			self.assertEqual((seen[e["id"]]["role"], seen[e["id"]]["admin_view"]), ("viewer", True))
		self.assertEqual(seen[private["id"]]["owner"]["id"], account_id(self.me))
		self.assertEqual(seen[later["id"]]["owner"]["id"], account_id(self.partner))
		self.assertNotIn(draft["id"], seen, "drafts stay their creator's")
		self.assertEqual(call("GET", f"agenda/events/{draft['id']}", as_user=self.admin)[0], 404)
		one = call("GET", f"agenda/events/{private['id']}", as_user=self.admin)
		self.assertEqual((one[0], one[1]["admin_view"], one[1]["role"]), (200, True, "viewer"))
		ranged = call(
			"GET",
			"agenda/events",
			query={
				"from": utcnow().isoformat() + "+00:00",
				"to": (utcnow() + dt.timedelta(days=7)).isoformat() + "+00:00",
			},
			as_user=self.admin,
		)
		self.assertIn(private["id"], {e["id"] for e in ranged[1]["events"]})

		# Never more than seeing: no change, no deletion, no leaving.
		self.assertEqual(
			call("PATCH", f"agenda/events/{private['id']}", {"title": "Changed"}, as_user=self.admin)[1][
				"code"
			],
			"read_only",
		)
		self.assertEqual(
			call("DELETE", f"agenda/events/{private['id']}", as_user=self.admin)[1]["code"], "read_only"
		)
		self.assertEqual(
			call("GET", f"agenda/events/{private['id']}", as_user=self.me)[1]["title"], "Private"
		)
		self.assertEqual(
			{s["user"]: s["role"] for s in agenda.collab.shares("agenda", [mine["id"]])[mine["id"]]}, shares
		)
		self.assertEqual({(r.user, r.due_at) for r in reminders.pending("agenda", mine["id"])}, pending)
		self.assertNotIn(self.admin, {r.user for r in reminders.pending("agenda", private["id"])})

		# Ordinary people, administrators without two-factor, and without Agenda: unchanged.
		self.assertNotIn(private["id"], self.seen(self.partner))
		self.assertEqual(call("GET", f"agenda/events/{private['id']}", as_user=self.partner)[0], 404)
		self.assertNotIn(private["id"], self.seen(self.unenrolled))
		self.assertEqual(
			call("GET", "agenda/upcoming", as_user=self.admin_no_agenda)[1]["code"], "app_access_denied"
		)

		# A real share keeps its own role.
		shared = self.create(
			self.me, title="Shared", people=[{"id": account_id(self.admin), "role": "editor"}]
		)
		self.assertEqual(
			(self.seen(self.admin)[shared["id"]]["role"], self.seen(self.admin)[shared["id"]]["admin_view"]),
			("editor", False),
		)
		self.assertFalse(self.seen(self.me)[private["id"]]["admin_view"])

		# Off again: the usual rules at once.
		self.switch(False)
		self.assertNotIn(private["id"], self.seen(self.admin))
		self.assertEqual(call("GET", f"agenda/events/{private['id']}", as_user=self.admin)[0], 404)
		self.assertIn(shared["id"], self.seen(self.admin))
