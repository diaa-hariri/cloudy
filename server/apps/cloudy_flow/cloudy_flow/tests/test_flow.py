import datetime as dt
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor

import frappe
from cloudy_core import apps, collab
from cloudy_core.collab import utcnow
from cloudy_core.identity import accounts
from cloudy_core.tests.utils import call, cleanup, make_user, purge_test_app_data
from cloudy_core.timeutil import utc_to_wall
from frappe.tests import IntegrationTestCase

from cloudy_flow import flow

ZONE = "Europe/Zurich"


def uid() -> str:
	return str(uuid.uuid4())


def day(offset: int = 0) -> str:
	return (utc_to_wall(utcnow(), ZONE).date() + dt.timedelta(days=offset)).isoformat()


class TestFlow(IntegrationTestCase):
	def setUp(self):
		self.was_on = apps.enabled("flow")
		self.floor = frappe.db.get_default(flow.FLOOR_KEY)
		apps.set_enabled("Administrator", "flow", True)
		self.me = make_user("fme", apps=("flow",))
		self.other = make_user("fother", apps=("flow",))
		frappe.db.commit()

	def tearDown(self):
		frappe.db.rollback()
		apps.set_enabled("Administrator", "flow", self.was_on)
		frappe.db.set_default(flow.FLOOR_KEY, self.floor or "")
		purge_test_app_data()
		cleanup()

	def ok(self, method, path, body=None, user=None, status=200, query=None):
		got, out = call(method, path, body, query=query, as_user=user or self.me)
		self.assertEqual(got, status, out)
		return out

	def refused(self, status, code, method, path, body=None, user=None):
		got, out = call(method, path, body, as_user=user or self.me)
		self.assertEqual((got, out["code"]), (status, code), out)

	def task(self, title="Call the accountant", user=None, **fields):
		return self.ok("POST", "flow/tasks", {"id": uid(), "title": title, **fields}, user, 201)

	def project(self, name="Flower Shop", user=None, **fields):
		return self.ok("POST", "flow/projects", {"id": uid(), "name": name, **fields}, user, 201)

	def user(self, label, **options):
		"""Saved: a refused request rolls back what is not."""
		user = make_user(label, **options)
		frappe.db.commit()
		return user

	def account(self, user):
		return accounts.get_account(user).name

	def draft(self, days=7, user=None):
		body = {"id": uid(), "starts_on": day(), "ends_on": day(days - 1), "time_zone": ZONE}
		return self.ok("POST", "flow/sprints", body, user, 201)

	def running(self, days=7):
		return self.ok("POST", f"flow/sprints/{self.draft(days)['id']}/start", {})

	def changes(self, since=None, user=None):
		query = {} if since is None else {"since": str(since)}
		status, out = call("GET", "flow/changes", query=query, as_user=user or self.me)
		self.assertEqual(status, 200, out)
		return out

	def expire(self, sprint_id):
		"""The sprint's last midnight has passed."""
		frappe.db.sql(
			f"update `{flow.SPRINTS}` set ends_at = %s where id = %s",
			(utcnow() - dt.timedelta(minutes=5), sprint_id),
		)
		frappe.db.commit()

	def test_off_by_default_role_needed_and_not_frappes_own(self):
		apps.set_enabled("Administrator", "flow", False)
		self.refused(403, "app_disabled", "GET", "flow/changes")
		apps.set_enabled("Administrator", "flow", True)
		plain = make_user("fplain")
		self.refused(403, "app_access_denied", "GET", "flow/changes", user=plain)
		self.assertNotIn("Flow User", frappe.get_roles(self.me), "Frappe's role opens its AI agents")
		self.assertEqual(frappe.db.get_value("Role", "Cloudy Flow User", "desk_access"), 0)

	def test_offline_writes_are_safe_to_repeat(self):
		body = {"id": uid(), "title": "  Send   the quotation ", "scheduled_on": day(3), "priority": 2}
		first = self.ok("POST", "flow/tasks", body, status=201)
		self.assertEqual((first["title"], first["scheduled_on"]), ("Send the quotation", day(3)))
		self.assertEqual(self.ok("POST", "flow/tasks", body, status=201), first)
		path = f"flow/tasks/{first['id']}"
		done = self.ok("PATCH", path, {"done": True})
		self.assertEqual(
			self.ok("PATCH", path, {"done": True}), done, "a repeated completion changes nothing"
		)
		# Different fields from two devices both survive.
		self.ok("PATCH", path, {"title": "Send the offer"})
		self.ok("PATCH", path, {"note": "By e-mail"})
		both = self.ok("PATCH", path, {"done": False})
		self.assertEqual(
			(both["title"], both["note"], both["done_at"]), ("Send the offer", "By e-mail", None)
		)
		self.refused(409, "id_taken", "POST", "flow/tasks", body, self.other)
		self.refused(400, "validation_error", "PATCH", path, {"title": "   "})
		self.refused(400, "validation_error", "PATCH", path, {"scheduled_on": "2026-02-30"})

	def test_my_day_is_kept_apart_from_the_date(self):
		t = self.task(scheduled_on=day(5))
		path = f"flow/tasks/{t['id']}"
		self.assertEqual(self.ok("PATCH", path, {"day_on": day()})["scheduled_on"], day(5))
		self.assertEqual(self.ok("PATCH", path, {"scheduled_on": None})["day_on"], day())
		self.assertIsNone(self.ok("PATCH", path, {"day_on": None})["day_on"])

	def test_summary_for_home(self):
		self.task(scheduled_on=day())
		self.task(scheduled_on=day(-3), day_on=day())
		self.task(scheduled_on=day(-1))
		self.task(day_on=day(-1))
		self.task(scheduled_on=day(4))
		self.task()
		done = self.task(day_on=day())
		self.ok("PATCH", f"flow/tasks/{done['id']}", {"done": True})
		self.task(user=self.other, scheduled_on=day())
		got = call("GET", "flow/summary", query={"day": day()}, as_user=self.me)
		self.assertEqual(got, (200, {"open": 2, "done": 1, "earlier": 2}))
		status, out = call("GET", "flow/summary", query={"day": "2026-02-31"}, as_user=self.me)
		self.assertEqual((status, out["code"]), (400, "validation_error"))

	def test_delete_restore_and_sync(self):
		p = self.project()
		t = self.task(note="Two pages", project=p["id"], scheduled_on=day(1), priority=1)
		cursor = self.changes()["seq"]
		self.assertEqual(self.changes(cursor)["tasks"], [])
		for _ in range(2):
			self.ok("DELETE", f"flow/tasks/{t['id']}", status=204)
		got = self.changes(cursor)
		self.assertEqual(
			(got["full"], [(x["id"], x["deleted"]) for x in got["tasks"]]), (False, [(t["id"], True)])
		)
		self.refused(404, "not_found", "PATCH", f"flow/tasks/{t['id']}", {"title": "x"})
		again = self.ok("POST", "flow/tasks", {"id": t["id"], "title": "x"}, status=201)
		self.assertTrue(again["deleted"], "a late retry does not bring it back")
		back = self.ok("POST", f"flow/tasks/{t['id']}/restore")
		for field in ("title", "note", "project", "scheduled_on", "priority"):
			self.assertEqual(back[field], t[field])
		# A cursor from before a database restore, or older than the kept deletions, gets everything.
		self.assertTrue(self.changes(collab.current_seq("flow") + 50)["full"])
		self.ok("DELETE", f"flow/tasks/{t['id']}", status=204)
		frappe.db.sql(
			f"update `{flow.TASKS}` set updated = %s where id = %s", (utcnow() - dt.timedelta(31), t["id"])
		)
		flow.daily()
		frappe.db.commit()
		self.assertTrue(self.changes(cursor)["full"])
		self.refused(404, "not_found", "POST", f"flow/tasks/{t['id']}/restore")

	def test_nobody_reaches_another_accounts_data(self):
		t, p, s = self.task(), self.project(), self.running()
		theirs = self.task("Mine", self.other)
		for method, path, body in (
			("PATCH", f"flow/tasks/{t['id']}", {"title": "x"}),
			("DELETE", f"flow/tasks/{t['id']}", None),
			("POST", f"flow/tasks/{t['id']}/restore", None),
			("PATCH", f"flow/projects/{p['id']}", {"name": "x"}),
			("DELETE", f"flow/projects/{p['id']}", None),
			("PATCH", f"flow/sprints/{s['id']}", {"name": "x"}),
			("DELETE", f"flow/sprints/{s['id']}", None),
			("POST", f"flow/sprints/{s['id']}/tasks", {"add": [theirs["id"]]}),
			("POST", f"flow/sprints/{s['id']}/start", {}),
			("POST", f"flow/sprints/{s['id']}/end", None),
			("GET", f"flow/sprints/{s['id']}/result", None),
			("PATCH", f"flow/tasks/{theirs['id']}", {"project": p["id"]}),
			("PATCH", f"flow/tasks/{theirs['id']}", {"sprint": s["id"]}),
		):
			self.refused(404, "not_found", method, path, body, self.other)
		linked = self.task("Linked", self.other, project=p["id"], sprint=s["id"])
		self.assertEqual((linked["project"], linked["sprint"]), (None, None))
		self.refused(
			404, "not_found", "POST", f"flow/sprints/{s['id']}/tasks", {"add": [t["id"], theirs["id"]]}
		)
		seen = self.changes(user=self.other)
		self.assertEqual({x["title"] for x in seen["tasks"]}, {"Mine", "Linked"})
		self.assertEqual((seen["projects"], seen["sprints"]), ([], []))
		found = self.ok("POST", "flow/tasks/search", {"state": "deleted"}, self.other)
		self.assertEqual(found["tasks"], [])
		self.assertIsNone(self.changes()["tasks"][0]["sprint"], "the refused request changed nothing")

	def test_projects(self):
		a, b = self.project("A"), self.project("B")
		self.assertNotEqual(a["color"], b["color"], "an unused colour first")
		t = self.task(project=a["id"])
		self.assertTrue(self.ok("PATCH", f"flow/projects/{a['id']}", {"archived": True})["archived"])
		cursor = self.changes()["seq"]
		for _ in range(2):
			self.ok("DELETE", f"flow/projects/{a['id']}", status=204)
		got = self.changes(cursor)
		self.assertEqual([(x["id"], x["project"]) for x in got["tasks"]], [(t["id"], None)])
		self.assertEqual([x["id"] for x in got["projects"]], [b["id"]], "always the whole list")
		late = self.task("Written offline", project=a["id"])
		self.assertIsNone(late["project"], "kept, without the project that is gone")

	def test_sprint_from_plan_to_result(self):
		p = self.project()
		one, two, three = (self.task(x, project=p["id"]) for x in ("One", "Two", "Three"))
		d = self.draft(14)
		self.assertEqual((d["number"], d["state"]), (1, "draft"))
		path = f"flow/sprints/{d['id']}"
		self.refused(409, "sprint_not_started", "POST", f"{path}/end")
		self.ok("POST", f"{path}/tasks", {"add": [one["id"], two["id"], three["id"]]})
		started = self.ok("POST", f"{path}/start", {})
		self.assertEqual((started["state"], started["ends_on"]), ("active", day(13)))
		self.assertEqual(self.ok("POST", f"{path}/start", {}), started, "a repeated start changes nothing")
		self.refused(409, "sprint_started", "DELETE", path)
		self.refused(409, "sprint_started", "PATCH", path, {"starts_on": day(1)})
		self.refused(400, "validation_error", "PATCH", path, {"ends_on": day(200)})
		self.refused(409, "sprint_not_ended", "GET", f"{path}/result")
		# Added midway counts, taken out does not; a completed task that is deleted counts, an open one does not.
		four = self.task("Four", sprint=d["id"])
		self.ok("POST", f"{path}/tasks", {"remove": [three["id"]]})
		self.ok("PATCH", f"flow/tasks/{one['id']}", {"done": True})
		self.ok("DELETE", f"flow/tasks/{one['id']}", status=204)
		self.assertIn(one["id"], {t["id"] for t in self.changes()["tasks"]}, "still counted by the apps")
		gone = self.task("Gone", sprint=d["id"])
		self.ok("DELETE", f"flow/tasks/{gone['id']}", status=204)
		result = self.ok("POST", f"{path}/end")
		self.assertEqual((result["sprint"]["total"], result["sprint"]["done"]), (3, 1))
		self.assertEqual({t["title"]: (t["done"], t["open"]) for t in result["tasks"]},
			{"One": (True, False), "Two": (False, True), "Four": (False, True)})  # fmt: skip
		self.assertEqual(result["tasks"][0]["project_name"], "Flower Shop")
		# Nothing done later changes the result, and the tasks themselves were not touched.
		self.assertEqual(
			self.ok("PATCH", f"flow/tasks/{two['id']}", {"title": "Renamed"})["scheduled_on"], None
		)
		self.ok("PATCH", f"flow/tasks/{four['id']}", {"done": True})
		self.ok("PATCH", f"flow/projects/{p['id']}", {"name": "Other"})
		again = self.ok("POST", f"{path}/end")
		self.assertEqual(again["sprint"], result["sprint"])
		self.assertEqual({(t["title"], t["done"], t["project_name"]) for t in again["tasks"]},
			{(t["title"], t["done"], t["project_name"]) for t in result["tasks"]})  # fmt: skip
		# "Add to next sprint": the task moves, the old result stays.
		n = self.draft()
		self.assertEqual(n["number"], 2)
		moved = self.ok("POST", f"flow/sprints/{n['id']}/tasks", {"add": [two["id"]]})
		self.assertEqual([t["sprint"] for t in moved["tasks"]], [n["id"]])
		self.refused(409, "sprint_ended", "PATCH", f"flow/tasks/{two['id']}", {"sprint": d["id"]})
		self.refused(409, "sprint_ended", "POST", f"{path}/tasks", {"add": [two["id"]]})
		for _ in range(2):
			self.ok("DELETE", f"flow/sprints/{n['id']}", status=204)
		self.assertIsNone(self.ok("PATCH", f"flow/tasks/{two['id']}", {})["sprint"])

	def test_a_sprint_ends_by_itself_before_anything_else_happens(self):
		s = self.running()
		a, b = self.task("A", sprint=s["id"]), self.task("B", sprint=s["id"])
		self.ok("PATCH", f"flow/tasks/{a['id']}", {"done": True})
		self.expire(s["id"])
		# A completion written offline before midnight and received after it: done, but not in this result.
		self.assertTrue(self.ok("PATCH", f"flow/tasks/{b['id']}", {"done": True})["done_at"])
		result = self.ok("GET", f"flow/sprints/{s['id']}/result")
		self.assertEqual((result["sprint"]["done"], result["sprint"]["total"]), (1, 2))
		self.assertEqual(result["sprint"]["closed_by"], "auto")
		self.assertEqual(result["sprint"]["closed_at"], result["sprint"]["ends_at"])
		late = self.task("Written offline in the sprint", sprint=s["id"])
		self.assertIsNone(late["sprint"])
		# Only reading is enough, and it is saved.
		s = self.running()
		self.expire(s["id"])
		self.assertEqual(self.changes()["sprints"][-1]["state"], "ended")
		frappe.db.rollback()
		self.assertEqual(
			frappe.db.sql(f"select state from `{flow.SPRINTS}` where id = %s", s["id"])[0][0], "ended"
		)
		# And without anyone, the scheduled job.
		s = self.running()
		self.expire(s["id"])
		self.assertGreaterEqual(flow.close_overdue(), 1)
		self.assertEqual(flow.close_overdue(), 0)

	def test_midnight_follows_the_time_zone(self):
		body = {"starts_on": "2026-10-20", "ends_on": "2026-10-25", "time_zone": ZONE}
		# The clocks go back on 25 October 2026: midnight after it is 23:00 UTC, no longer 22:00.
		self.assertEqual(flow._period(body)["ends_at"], dt.datetime(2026, 10, 25, 23))
		self.assertEqual(
			flow._period({**body, "ends_on": "2026-10-24"})["ends_at"], dt.datetime(2026, 10, 24, 22)
		)
		amman = flow._period({**body, "time_zone": "Asia/Amman"})["ends_at"]
		self.assertEqual(amman, dt.datetime(2026, 10, 25, 21))
		bad = {"id": uid(), **body, "time_zone": "Mars/Base"}
		self.refused(400, "validation_error", "POST", "flow/sprints", bad)
		self.refused(
			400,
			"validation_error",
			"POST",
			"flow/sprints",
			{**bad, "time_zone": ZONE, "ends_on": "2026-10-19"},
		)

	def test_several_sprints_and_a_task_in_only_one(self):
		one, two, third = self.running(), self.running(14), self.draft()
		self.assertEqual((one["number"], two["number"], third["number"]), (1, 2, 3))
		self.assertEqual([s["state"] for s in self.changes()["sprints"]], ["active", "active", "draft"])
		t, other = self.task("Shared by none", sprint=one["id"]), self.task("Free")
		for target in (two, third):
			# All or nothing: the free task is not added either.
			self.refused(
				409,
				"task_in_sprint",
				"POST",
				f"flow/sprints/{target['id']}/tasks",
				{"add": [other["id"], t["id"]]},
			)
		now = {x["id"]: x["sprint"] for x in self.changes()["tasks"]}
		self.assertEqual(now, {t["id"]: one["id"], other["id"]: None})
		# Moving it is one deliberate change of the task itself; it is never in both.
		self.assertEqual(
			self.ok("PATCH", f"flow/tasks/{t['id']}", {"sprint": two["id"]})["sprint"], two["id"]
		)
		self.assertEqual(self.ok("POST", f"flow/sprints/{one['id']}/end")["sprint"]["total"], 0)
		# Unfinished in an ended sprint: free for the next, and the old result stays.
		result = self.ok("POST", f"flow/sprints/{two['id']}/end")
		self.assertEqual([x["open"] for x in result["tasks"]], [True])
		self.ok("POST", f"flow/sprints/{third['id']}/tasks", {"add": [t["id"]]})
		again = self.ok("GET", f"flow/sprints/{two['id']}/result")
		self.assertEqual((again["sprint"]["total"], [x["open"] for x in again["tasks"]]), (1, [False]))

	def test_two_devices_put_a_task_in_two_sprints_at_once(self):
		sprints = [self.running(), self.running()]
		tasks = [self.task(f"Wanted {n}")["id"] for n in range(6)]
		site, me = frappe.local.site, self.me
		for task_id in tasks:
			gate = threading.Barrier(2)

			def add(sprint_id, task_id=task_id, gate=gate):
				frappe.init(site)
				frappe.connect()
				try:
					gate.wait(10)
					return call("POST", f"flow/sprints/{sprint_id}/tasks", {"add": [task_id]}, as_user=me)
				finally:
					frappe.destroy()

			with ThreadPoolExecutor(2) as pool:
				answers = list(pool.map(add, [s["id"] for s in sprints]))
			self.assertEqual(sorted(a[0] for a in answers), [200, 409], answers)
			won = sprints[[a[0] for a in answers].index(200)]["id"]
			frappe.db.rollback()
			self.assertEqual(
				frappe.db.sql(f"select sprint from `{flow.TASKS}` where id = %s", task_id)[0][0], won
			)

	def test_a_task_given_to_someone(self):
		me, other = self.account(self.me), self.account(self.other)
		self.assertEqual(
			[(p["id"], p["me"]) for p in self.ok("GET", "flow/people")["people"]
				if p["id"] in (me, other)], [(me, True), (other, False)])  # fmt: skip
		outsider = self.user("foutsider")
		self.assertNotIn(self.account(outsider), [p["id"] for p in self.ok("GET", "flow/people")["people"]])
		secret, start = self.task("Private"), self.changes(user=self.other)["seq"]
		p = self.project("Garden")
		t = self.task("Tidy the room", project=p["id"], day_on=day(), assignees=[other])
		path = f"flow/tasks/{t['id']}"
		self.assertEqual((t["mine"], [p["id"] for p in t["assignees"]], t["owner"]), (True, [other], None))
		got = self.changes(start, self.other)
		self.assertEqual([x["id"] for x in got["tasks"]], [t["id"]], "one record, and only this one")
		self.assertEqual([(x["name"], x["access"], x["manage"], x["members"]) for x in got["projects"]],
			[("Garden", "limited", False, [])])  # fmt: skip
		seen = got["tasks"][0]
		self.assertEqual((seen["mine"], seen["owner"]["id"], seen["project"], seen["day_on"]),
			(False, me, p["id"], None))  # fmt: skip
		self.assertNotIn("@", str(got), "no address is given")
		# Both change it; each has their own My Day.
		self.ok("PATCH", path, {"day_on": day(1), "done": True}, self.other)
		now = self.ok("PATCH", path, {})
		self.assertEqual((now["day_on"], bool(now["done_at"])), (day(), True))
		self.assertEqual(self.ok("PATCH", path, {"done": False}, self.other)["day_on"], day(1))
		found = self.ok("POST", "flow/tasks/search", {"state": "done"}, self.other)
		self.assertEqual(found["tasks"], [])
		# What only the owner decides.
		for body in ({"assignees": []}, {"project": None}):
			self.refused(403, "read_only", "PATCH", path, body, self.other)
		self.refused(403, "read_only", "DELETE", path, user=self.other)
		self.refused(404, "not_found", "PATCH", f"flow/tasks/{secret['id']}", {"title": "x"}, self.other)
		for who in (self.account(outsider), uid()):
			self.refused(409, "not_eligible", "PATCH", path, {"assignees": [who]})
		self.assertEqual(self.task("Kept", assignees=[self.account(outsider)])["assignees"], [])
		# Taken back: gone from the other person's devices, without what it says now.
		cursor = self.changes(user=self.other)["seq"]
		self.ok("PATCH", path, {"assignees": [], "title": "Something else"})
		gone = self.changes(cursor, self.other)["tasks"]
		self.assertEqual([(x["id"], x["deleted"], x["title"]) for x in gone], [(t["id"], True, "")])
		self.assertEqual(self.changes(user=self.other)["tasks"], [])
		self.refused(404, "not_found", "PATCH", path, {"done": True}, self.other)
		# Given again, it comes back, and My Day starts afresh.
		self.ok("PATCH", path, {"assignees": [other]})
		again = self.changes(cursor, self.other)["tasks"]
		self.assertEqual([(x["title"], x["day_on"], x["deleted"]) for x in again],
			[("Something else", None, False)])  # fmt: skip

	def listed(self, user):
		"""What this person sees: projects by name with their access, and the titles of the tasks."""
		got = self.changes(user=user)
		return {p["name"]: p["access"] for p in got["projects"]}, {x["title"] for x in got["tasks"]}

	def test_a_shared_project(self):
		third = self.user("fthird", apps=("flow",))
		me, two, three = (self.account(u) for u in (self.me, self.other, third))
		private = self.task("Private")
		secret = self.project("Secret")
		self.task("Secret task", project=secret["id"])
		p = self.project("Holidays", members=[me, two, self.account(self.user("fnoflow"))])
		self.assertEqual(
			[(x["id"], x["me"]) for x in p["members"]], [(me, True), (two, False)], "the owner first"
		)
		self.assertEqual((p["access"], p["mine"], p["manage"], p["owner"]), ("full", True, True, None))
		book = self.task("Book the train", project=p["id"], day_on=day(), scheduled_on=day())
		path, project = f"flow/tasks/{book['id']}", f"flow/projects/{p['id']}"
		self.assertEqual(self.listed(self.other), ({"Holidays": "full"}, {"Book the train"}))
		self.assertEqual(self.listed(third), ({}, set()))
		seen = self.changes(user=self.other)
		self.assertNotIn("@", str(seen))
		self.assertEqual((seen["projects"][0]["owner"]["id"], seen["projects"][0]["manage"]), (me, False))
		self.assertEqual((seen["tasks"][0]["day_on"], seen["tasks"][0]["assignees"]), (None, []))
		# A member works on its tasks and adds some; what they put in their own My Day is theirs.
		self.assertEqual(self.ok("GET", "flow/summary", user=self.other, query={"day": day()})["open"], 0)
		done = self.ok(
			"PATCH", path, {"title": "Book the night train", "day_on": day(), "done": True}, self.other
		)
		self.assertEqual(
			(done["title"], done["mine"], done["day_on"]), ("Book the night train", False, day())
		)
		self.assertEqual(self.ok("GET", "flow/summary", user=self.other, query={"day": day()})["done"], 1)
		self.assertEqual(self.ok("PATCH", path, {"done": False, "day_on": None}, self.other)["day_on"], None)
		self.assertEqual(self.ok("PATCH", path, {})["day_on"], day())
		theirs = self.task("Pack the tent", self.other, project=p["id"])
		self.assertIn("Pack the tent", self.listed(self.me)[1])
		self.ok("PATCH", path, {"assignees": [two]}, self.other)
		self.assertEqual([x["id"] for x in self.ok("PATCH", path, {})["assignees"]], [two])
		# What stays with whoever wrote the task, and with the owner of the project.
		self.refused(409, "not_in_project", "PATCH", path, {"assignees": [three]}, self.other)
		self.refused(403, "read_only", "DELETE", path, user=self.other)
		self.refused(403, "read_only", "PATCH", path, {"project": None}, self.other)
		for method, body in (("PATCH", {"members": []}), ("PATCH", {"name": "x"}), ("DELETE", None)):
			self.refused(403, "read_only", method, project, body, self.other)
			self.refused(404, "not_found", method, project, body, third)
		self.refused(404, "not_found", "PATCH", f"flow/tasks/{private['id']}", {"title": "x"}, self.other)
		self.refused(404, "not_found", "PATCH", path, {"title": "x"}, third)
		self.refused(409, "not_eligible", "PATCH", project, {"members": [two, uid()]})
		found = self.ok("POST", "flow/tasks/search", {"state": "done", "project": secret["id"]}, self.other)
		self.assertEqual(found["tasks"], [])
		# Its owner can take someone else's task out of it, and then no longer sees it.
		cursor = self.changes()["seq"]
		out = self.ok("PATCH", f"flow/tasks/{theirs['id']}", {"project": None})
		self.assertEqual((out["title"], out["deleted"]), ("", True))
		self.assertEqual(
			[(x["id"], x["deleted"]) for x in self.changes(cursor)["tasks"]], [(theirs["id"], True)]
		)
		mine = next(x for x in self.changes(user=self.other)["tasks"] if x["id"] == theirs["id"])
		self.assertIsNone(mine["project"], "kept by the person who wrote it")

	def test_an_id_used_twice_opens_nothing(self):
		"""Devices choose the ids: one already used by a task cannot become a project, nor the other way round."""
		third = self.user("fthird", apps=("flow",))
		two, three = self.account(self.other), self.account(third)
		given = self.task("Between us", assignees=[two])
		p = self.project("Ours", members=[two])
		self.refused(409, "id_taken", "POST", "flow/projects",
			{"id": given["id"], "name": "x", "members": [three]}, self.other)  # fmt: skip
		self.refused(
			409,
			"id_taken",
			"POST",
			"flow/tasks",
			{"id": p["id"], "title": "x", "assignees": [three]},
			self.other,
		)
		self.refused(409, "id_taken", "POST", "flow/sprints",
			{"id": given["id"], "starts_on": day(), "ends_on": day(6), "time_zone": ZONE}, self.other)  # fmt: skip
		self.assertEqual(self.listed(third), ({}, set()))
		# The two kinds of shares are apart, whatever the ids are.
		collab.set_share(flow.MEMBERS, given["id"], self.me, third, "editor", self.me)
		collab.set_share(flow.APP, p["id"], self.me, third, "editor", self.me)
		frappe.db.commit()
		self.assertEqual(self.listed(third), ({}, set()))

	def test_a_new_member_never_sees_what_was_deleted(self):
		p = self.project("Garden")
		old, kept = self.task("A surprise for you", project=p["id"]), self.task("Roses", project=p["id"])
		self.ok("DELETE", f"flow/tasks/{old['id']}", status=204)
		cursor = self.changes(user=self.other)["seq"]
		self.ok("PATCH", f"flow/projects/{p['id']}", {"members": [self.account(self.other)]})
		got = self.changes(cursor, self.other)
		self.assertEqual([x["title"] for x in got["tasks"]], ["Roses"])
		# Deleted once they are in: their devices only learn that it is gone.
		self.ok("DELETE", f"flow/tasks/{kept['id']}", status=204)
		got = self.changes(cursor, self.other)
		self.assertEqual([(x["title"], x["deleted"]) for x in got["tasks"]], [("", True)])

	def test_someone_given_a_task_sees_only_that_of_its_project(self):
		third = self.user("fthird", apps=("flow",))
		two, three = self.account(self.other), self.account(third)
		p = self.project("Kitchen", members=[three])
		self.task("Choose the tiles", project=p["id"])
		given = self.task("Paint the wall", project=p["id"], assignees=[two])
		path, project = f"flow/tasks/{given['id']}", f"flow/projects/{p['id']}"
		self.assertEqual(self.listed(self.other), ({"Kitchen": "limited"}, {"Paint the wall"}))
		seen = self.changes(user=self.other)["projects"][0]
		self.assertEqual(
			(seen["members"], seen["manage"], seen["owner"]["id"]), ([], False, self.account(self.me))
		)
		self.assertNotIn(three, str(self.changes(user=self.other)), "who else is in it stays unsaid")
		self.assertEqual(self.listed(third)[1], {"Choose the tiles", "Paint the wall"})
		for body in ({"members": [two]}, {"name": "x"}):
			self.refused(403, "read_only", "PATCH", project, body, self.other)
		self.refused(403, "read_only", "PATCH", path, {"assignees": []}, self.other)
		own = self.task("My own", self.other, project=p["id"])
		self.assertIsNone(own["project"], "nothing is added to a project one is not in")
		self.refused(403, "read_only", "PATCH", f"flow/tasks/{own['id']}", {"project": p["id"]}, self.other)
		# The same project sent back with other changes is no move.
		self.ok("PATCH", path, {"project": p["id"], "title": "Paint the walls"}, self.other)
		# Added as a member: everything, and what was completed long ago can be looked up.
		cursor = self.changes(user=self.other)["seq"]
		self.assertEqual(len(self.ok("PATCH", project, {"members": [three, two]})["members"]), 3)
		got = self.changes(cursor, self.other)
		self.assertEqual({x["title"] for x in got["tasks"]}, {"Choose the tiles", "Paint the walls"})
		self.assertEqual(got["projects"][0]["access"], "full")
		# Taken out: only the task they were given stays.
		cursor = self.changes(user=self.other)["seq"]
		self.ok("PATCH", project, {"members": [three]})
		got = self.changes(cursor, self.other)
		self.assertEqual(
			{x["title"]: x["deleted"] for x in got["tasks"]}, {"": True, "Paint the walls": False}
		)
		self.assertEqual(self.listed(self.other), ({"Kitchen": "limited"}, {"Paint the walls", "My own"}))
		# No longer given the task either: nothing is left of the project. The member still sees it.
		self.ok("PATCH", path, {"assignees": []})
		self.assertEqual(self.listed(self.other), ({}, {"My own"}))
		self.assertIn("Paint the walls", self.listed(third)[1])
		# Given and taken back while a member: nothing is lost on the way.
		self.ok("PATCH", path, {"assignees": [three]})
		cursor = self.changes(user=third)["seq"]
		self.ok("PATCH", path, {"assignees": []})
		self.assertEqual([x["deleted"] for x in self.changes(cursor, third)["tasks"]], [False])
		# Out and in again between two looks: the devices keep the tasks.
		cursor = self.changes(user=third)["seq"]
		self.ok("PATCH", project, {"members": []})
		self.ok("PATCH", project, {"members": [three]})
		got = self.changes(cursor, third)["tasks"]
		self.assertEqual({(x["title"], x["deleted"]) for x in got}, {("Choose the tiles", False), ("Paint the walls", False)})  # fmt: skip

	def test_a_shared_project_ends(self):
		boss = self.user("fboss", apps=("flow",), admin=True)
		me, two = self.account(self.me), self.account(self.other)
		p = self.project("Move house", members=[two])
		project = f"flow/projects/{p['id']}"
		# An administrator who is not in it does not learn that it exists; one who is manages its members.
		self.refused(404, "not_found", "PATCH", project, {"members": []}, boss)
		self.ok("PATCH", project, {"members": [two, self.account(boss)]})
		self.assertTrue(self.changes(user=boss)["projects"][0]["manage"])
		self.refused(403, "read_only", "DELETE", project, user=boss)
		self.assertEqual(len(self.ok("PATCH", project, {"members": [me, two]}, boss)["members"]), 0)
		self.assertEqual(self.listed(boss), ({}, set()))
		mine, theirs = self.task("Boxes", project=p["id"]), self.task("Van", self.other, project=p["id"])
		both = self.task("Keys", project=p["id"], assignees=[two])
		# The member's sprint keeps what they do; what they no longer see leaves it.
		s = self.draft(user=self.other)
		self.ok("PATCH", f"flow/tasks/{theirs['id']}", {"assignees": [me, two]}, self.other)
		self.ok("POST", f"flow/sprints/{s['id']}/tasks", {"add": [theirs["id"], both["id"]]}, self.other)
		cursor = self.changes(user=self.other)["seq"]
		self.ok("DELETE", project, status=204)
		self.ok("DELETE", project, status=204)
		got = self.changes(cursor, self.other)
		self.assertEqual(got["projects"], [])
		self.assertEqual({x["id"]: x["deleted"] for x in got["tasks"]},
			{mine["id"]: True, theirs["id"]: False, both["id"]: False})  # fmt: skip
		self.assertEqual({x["project"] for x in got["tasks"]}, {None})
		self.assertEqual({x["sprint"] for x in got["tasks"] if not x["deleted"]}, {s["id"]})
		self.assertFalse(frappe.db.sql(f"select 1 from `{collab.SHARE}` where item = %s", p["id"]))

	def test_an_account_of_a_shared_project_is_deleted(self):
		third = self.user("fthird", apps=("flow",))
		two, three = self.account(self.other), self.account(third)
		p = self.project("Choir", members=[two, three])
		self.task("Print the scores", project=p["id"])
		self.task("Book the hall", self.other, project=p["id"])
		start = self.changes(user=third)["seq"]
		flow.purge_account(self.me)
		frappe.db.commit()
		self.assertEqual(self.listed(self.other), ({}, {"Book the hall"}))
		self.assertEqual(
			{(x["title"], x["deleted"]) for x in self.changes(start, third)["tasks"]}, {("", True)}
		)
		self.assertEqual(self.listed(third), ({}, set()))

	def test_a_task_given_to_several_people(self):
		third = self.user("fthird", apps=("flow",))
		me, two, three = (self.account(u) for u in (self.me, self.other, third))
		everyone = (self.me, self.other, third)
		starts = {u: self.changes(user=u)["seq"] for u in everyone}
		t = self.task("Clear the snow", assignees=[me, two, three, two], project=self.project("Mine")["id"])
		path = f"flow/tasks/{t['id']}"
		for user in everyone:
			seen = self.changes(starts[user], user)["tasks"]
			self.assertEqual([x["id"] for x in seen], [t["id"]], "one record")
			self.assertEqual({p["id"]: p["me"] for p in seen[0]["assignees"]},
				{a: a == self.account(user) for a in (me, two, three)})  # fmt: skip
			self.assertTrue(seen[0]["project"])
		self.assertNotIn("@", str(seen))
		# Changed and completed by one: for everybody. My Day is each person's own.
		self.ok("PATCH", path, {"day_on": day()}, third)
		self.ok("PATCH", path, {"title": "Clear the path", "done": True}, self.other)
		views = [self.ok("PATCH", path, {}, u) for u in everyone]
		self.assertEqual({(v["title"], bool(v["done_at"])) for v in views}, {("Clear the path", True)})
		self.assertEqual([v["day_on"] for v in views], [None, None, day()])
		self.ok("PATCH", path, {"done": False}, third)
		# One open sprint, whoever's it is.
		mine, theirs = self.draft(), self.draft(user=self.other)
		self.ok("POST", f"flow/sprints/{theirs['id']}/tasks", {"add": [t["id"]]}, self.other)
		self.refused(409, "task_in_sprint", "POST", f"flow/sprints/{mine['id']}/tasks", {"add": [t["id"]]})
		self.refused(409, "task_in_sprint", "PATCH", path, {"sprint": mine["id"]})
		self.assertEqual(
			[self.ok("PATCH", path, {}, u)["in_other_sprint"] for u in everyone], [True, False, True]
		)
		# Taking one person away touches only them, and keeps the others' My Day.
		cursor = self.changes(user=self.other)["seq"]
		now = self.ok("PATCH", path, {"assignees": [me, three]})
		self.assertEqual(([p["id"] for p in now["assignees"]], now["in_other_sprint"]), ([me, three], False))
		self.assertEqual([(x["deleted"], x["title"], x["assignees"]) for x in self.changes(cursor, self.other)["tasks"]],
			[(True, "", [])])  # fmt: skip
		self.refused(404, "not_found", "PATCH", path, {"done": True}, self.other)
		self.assertEqual(self.ok("PATCH", path, {}, third)["day_on"], day())
		self.refused(403, "read_only", "PATCH", path, {"assignees": [three]}, third)
		# Freed when the sprint is given up, also for those who never saw that sprint.
		self.ok("POST", f"flow/sprints/{mine['id']}/tasks", {"add": [t["id"]]})
		cursor = self.changes(user=third)["seq"]
		self.ok("DELETE", f"flow/sprints/{mine['id']}", status=204)
		self.assertEqual([x["in_other_sprint"] for x in self.changes(cursor, third)["tasks"]], [False])
		# Without its owner, and somebody whose account is disabled stays until taken away.
		frappe.db.set_value("User", third, "enabled", 0)
		frappe.db.commit()
		now = self.ok("PATCH", path, {"assignees": [three, two]})
		self.assertEqual(
			[(p["id"], p["initials"] == "?") for p in now["assignees"]], [(three, True), (two, False)]
		)
		self.refused(409, "sprint_of_another", "PATCH", path, {"sprint": self.draft()["id"]})
		self.assertEqual(self.ok("PATCH", path, {"assignees": []})["assignees"], [])

	def test_an_administrator_taken_off_a_task_keeps_nothing_of_it(self):
		boss = self.user("fboss", apps=("flow",), admin=True)
		child, chief = self.account(self.other), self.account(boss)
		t = self.task("Surprise", assignees=[chief, child])
		s = self.ok("POST", "flow/sprints", {"id": uid(), "starts_on": day(), "ends_on": day(6),
			"time_zone": ZONE, "person": child}, boss, 201)  # fmt: skip
		add = ("POST", f"flow/sprints/{s['id']}/tasks", {"add": [t["id"]]}, boss)
		self.ok(*add)
		self.ok("POST", f"flow/sprints/{s['id']}/start", {}, boss)
		self.ok("PATCH", f"flow/tasks/{t['id']}", {"assignees": [child], "title": "For the boss's birthday"})
		self.refused(404, "not_found", *add)
		self.assertFalse(self.changes(user=self.other)["tasks"][0]["sprint"])
		# Even if it were still there (an older row), the result leaves it out.
		frappe.db.sql(f"update `{flow.TASKS}` set sprint = %s where id = %s", (s["id"], t["id"]))
		frappe.db.commit()
		result = self.ok("POST", f"flow/sprints/{s['id']}/end", user=boss)
		self.assertEqual((result["tasks"], result["sprint"]["total"]), ([], 0))

	def test_shared_task_wanted_by_two_people_at_once(self):
		site = frappe.local.site
		sprints = {u: self.draft(user=u)["id"] for u in (self.me, self.other)}
		who = [self.account(u) for u in sprints]
		for n in range(6):
			task_id, gate = self.task(f"Both want it {n}", assignees=who)["id"], threading.Barrier(2)

			def add(user, task_id=task_id, gate=gate):
				frappe.init(site)
				frappe.connect()
				try:
					gate.wait(10)
					return call(
						"POST", f"flow/sprints/{sprints[user]}/tasks", {"add": [task_id]}, as_user=user
					)
				finally:
					frappe.destroy()

			with ThreadPoolExecutor(2) as pool:
				answers = list(pool.map(add, sprints))
			self.assertEqual(sorted(a[0] for a in answers), [200, 409], answers)

	def test_summary_counts_what_was_given(self):
		self.task("Today", scheduled_on=day(), assignees=[self.account(self.other)])
		out = call("GET", "flow/summary", query={"day": day()}, as_user=self.other)[1]
		self.assertEqual(out, {"open": 1, "done": 0, "earlier": 0})

	def test_a_sprint_prepared_for_someone(self):
		boss = self.user("fboss", apps=("flow",), admin=True)
		child = self.account(self.other)
		dates = {"starts_on": day(), "ends_on": day(6), "time_zone": ZONE}
		self.refused(403, "admin_required", "POST", "flow/sprints", {"id": uid(), **dates, "person": child})
		self.assertFalse(self.ok("GET", "flow/people")["plan_for_others"])
		self.assertTrue(self.ok("GET", "flow/people", user=boss)["plan_for_others"])
		self.refused(409, "not_eligible", "POST", "flow/sprints",
			{"id": uid(), **dates, "person": self.account(self.user("fnoflow"))}, boss)  # fmt: skip
		# The child has a life of their own, which the administrator never sees.
		private = self.task("Diary", self.other)
		own = self.draft(user=self.other)
		s = self.ok(
			"POST", "flow/sprints", {"id": uid(), **dates, "person": child, "name": "Holidays"}, boss, 201
		)
		self.assertEqual((s["number"], s["person"]["id"], s["manage"]), (1, child, True))
		path = f"flow/sprints/{s['id']}"
		p = self.project("Boss project", boss)
		given = self.task("Water the plants", boss, assignees=[child], project=p["id"])
		mine = self.task("My own work", boss)
		self.refused(404, "not_found", "POST", f"{path}/tasks", {"add": [private["id"]]}, boss)
		self.refused(409, "sprint_of_another", "POST", f"{path}/tasks", {"add": [mine["id"]]}, boss)
		self.ok("POST", f"{path}/tasks", {"add": [given["id"]]}, boss)
		self.ok("POST", f"{path}/start", {}, boss)
		view = self.changes(user=boss)
		self.assertEqual({x["title"] for x in view["tasks"]}, {"Water the plants", "My own work"})
		self.assertEqual([x["id"] for x in view["sprints"]], [s["id"]])
		# The child sees the sprint, does the work, and does not manage it.
		view = self.changes(user=self.other)
		shown = next(x for x in view["sprints"] if x["id"] == s["id"])
		self.assertEqual((shown["person"], shown["by"]["id"], shown["manage"]),
			(None, self.account(boss), False))  # fmt: skip
		for method, end, body in (("PATCH", "", {"name": "x"}), ("POST", "/end", None),
			("POST", "/tasks", {"remove": [given["id"]]}), ("POST", "/start", {})):  # fmt: skip
			self.refused(403, "read_only", method, path + end, body, self.other)
		self.refused(
			409, "task_in_sprint", "PATCH", f"flow/tasks/{given['id']}", {"sprint": own["id"]}, self.other
		)
		self.refused(409, "task_in_sprint", "POST", f"flow/sprints/{own['id']}/tasks", {"add": [given["id"]]}, self.other)  # fmt: skip
		self.ok("PATCH", f"flow/tasks/{given['id']}", {"done": True}, self.other)
		result = self.ok("POST", f"{path}/end", user=boss)
		self.assertEqual((result["sprint"]["done"], result["tasks"][0]["project_name"]), (1, "Boss project"))
		theirs = self.ok("GET", f"{path}/result", user=self.other)
		self.assertEqual(theirs["tasks"][0]["project_name"], "Boss project")
		self.refused(404, "not_found", "GET", f"{path}/result")

	def test_a_private_sprint_only_says_that_the_task_is_taken(self):
		boss = self.user("fboss", apps=("flow",), admin=True)
		given = self.task("Paint the fence", boss, assignees=[self.account(self.other)])
		own = self.draft(user=self.other)
		self.ok("POST", f"flow/sprints/{own['id']}/tasks", {"add": [given["id"]]}, self.other)
		seen = self.changes(user=boss)
		self.assertEqual((seen["sprints"], seen["tasks"][0]["sprint"]), ([], None))
		self.assertTrue(seen["tasks"][0]["in_other_sprint"])
		s = self.ok("POST", "flow/sprints", {"id": uid(), "starts_on": day(), "ends_on": day(6),
			"time_zone": ZONE, "person": self.account(self.other)}, boss, 201)  # fmt: skip
		self.refused(
			409, "task_in_sprint", "POST", f"flow/sprints/{s['id']}/tasks", {"add": [given["id"]]}, boss
		)
		# Once it is over, the administrator's devices learn that the task is free.
		self.ok("POST", f"flow/sprints/{own['id']}/start", {}, self.other)
		cursor = self.changes(user=boss)["seq"]
		self.ok("POST", f"flow/sprints/{own['id']}/end", user=self.other)
		self.assertEqual([x["in_other_sprint"] for x in self.changes(cursor, boss)["tasks"]], [False])
		self.ok("POST", f"flow/sprints/{s['id']}/tasks", {"add": [given["id"]]}, boss)
		# Given to someone else, the task leaves the sprint of the person who no longer does it.
		self.assertIsNone(self.ok("PATCH", f"flow/tasks/{given['id']}", {"assignees": []}, boss)["sprint"])

	def test_my_day_by_date_or_by_hand_and_personal(self):
		other = self.account(self.other)
		dated = self.task("Dated", scheduled_on=day(), assignees=[self.account(self.me), other])
		chosen = self.task("By hand", scheduled_on=day(3), assignees=[self.account(self.me), other])
		path = f"flow/tasks/{chosen['id']}"
		self.assertEqual(self.ok("PATCH", path, {"day_on": day()})["scheduled_on"], day(3), "its date stays")
		self.assertIsNone(
			next(x for x in self.changes(user=self.other)["tasks"] if x["id"] == chosen["id"])["day_on"]
		)
		count = lambda user: self.summary(user)["open"]  # noqa: E731
		self.assertEqual((count(self.me), count(self.other)), (2, 1))
		self.ok("PATCH", f"flow/tasks/{dated['id']}", {"day_on": day()}, self.other)
		self.assertEqual((count(self.me), count(self.other)), (2, 1), "both reasons, counted once")
		got = self.ok("PATCH", f"flow/tasks/{dated['id']}", {"day_on": None}, self.other)
		self.assertEqual((got["scheduled_on"], count(self.other)), (day(), 1), "still there by its date")
		got = self.ok("PATCH", path, {"day_on": None})
		self.assertEqual((got["scheduled_on"], count(self.me)), (day(3), 1))

	def summary(self, user):
		status, out = call("GET", "flow/summary", query={"day": day()}, as_user=user)
		self.assertEqual(status, 200, out)
		return out

	def test_an_administrator_who_is_one_no_longer(self):
		boss = self.user("fboss", apps=("flow",), admin=True)
		s = self.ok("POST", "flow/sprints", {"id": uid(), "starts_on": day(), "ends_on": day(6),
			"time_zone": ZONE, "person": self.account(self.other)}, boss, 201)  # fmt: skip
		cursor = self.changes(user=boss)["seq"]
		accounts.set_access(boss, apps={"flow": True}, admin=False)
		frappe.db.commit()
		self.refused(403, "read_only", "PATCH", f"flow/sprints/{s['id']}", {"name": "x"}, boss)
		self.assertEqual([x["deleted"] for x in self.changes(cursor, boss)["sprints"]], [True])
		now = self.changes(user=self.other)["sprints"][0]
		self.assertEqual((now["by"], now["manage"]), (None, True), "the person continues alone")
		self.refused(404, "not_found", "PATCH", f"flow/sprints/{s['id']}", {"name": "x"}, boss)

	def test_account_deletion_with_shared_work(self):
		boss = self.user("fboss", apps=("flow",), admin=True)
		child = self.account(self.other)
		s = self.ok("POST", "flow/sprints", {"id": uid(), "starts_on": day(), "ends_on": day(6),
			"time_zone": ZONE, "person": child}, boss, 201)  # fmt: skip
		t = self.task("Given", boss, assignees=[child], sprint=s["id"])
		back = self.task("From the child", self.other, assignees=[self.account(boss)])
		self.assertEqual(t["sprint"], s["id"])
		cursor = self.changes(user=boss)["seq"]
		collab.purge_user(self.other)  # Core's own hook runs first
		flow.purge_account(self.other)
		frappe.db.commit()
		got = self.changes(cursor, boss)
		self.assertEqual({x["id"]: (x["deleted"], x["assignees"], x["sprint"]) for x in got["tasks"]},
			{t["id"]: (False, [], None), back["id"]: (True, [], None)})  # fmt: skip
		self.assertEqual([x["deleted"] for x in got["sprints"]], [True])
		self.assertEqual(self.changes(user=boss)["sprints"], [])
		self.assertEqual(
			frappe.db.sql(f"select count(*) from `{flow.PERSONS}` where user = %s", self.other)[0][0], 0
		)

	def test_completed_tasks_in_pages(self):
		for i in range(5):
			t = self.task(f"Report {i}" if i else "100% ready")
			self.ok("PATCH", f"flow/tasks/{t['id']}", {"done": True})
		self.task("Report still open")
		seen, after = [], None
		for _ in range(3):
			page = self.ok(
				"POST",
				"flow/tasks/search",
				{"state": "done", "limit": 2, **({"after": after} if after else {})},
			)
			seen += [t["title"] for t in page["tasks"]]
			after = page["next"]
		self.assertIsNone(after)
		self.assertEqual(seen, ["Report 4", "Report 3", "Report 2", "Report 1", "100% ready"])
		found = self.ok("POST", "flow/tasks/search", {"state": "done", "text": "0% r"})
		self.assertEqual([t["title"] for t in found["tasks"]], ["100% ready"])
		self.assertEqual(
			self.ok("POST", "flow/tasks/search", {"state": "done", "text": "_eport"})["tasks"], []
		)
		self.refused(
			400, "validation_error", "POST", "flow/tasks/search", {"state": "done", "after": "nonsense"}
		)
		frappe.db.sql(f"update `{flow.TASKS}` set done_at = %s where owner_user = %s and done_at is not null",
			(utcnow() - dt.timedelta(20), self.me))  # fmt: skip
		frappe.db.commit()
		self.assertEqual([t["title"] for t in self.changes()["tasks"]], ["Report still open"])

	def test_an_archived_project_takes_its_tasks_out_of_every_view(self):
		p = self.project()
		statuses = [s["id"] for s in self.changes()["statuses"]]
		tasks = [
			self.task(f"In {s}", project=p["id"], status=s, scheduled_on=day(), day_on=day(), priority=1)
			for s in statuses
		]
		ids = {t["id"] for t in tasks}
		free = self.task("Elsewhere", scheduled_on=day())
		before = {t["id"]: t for t in self.changes()["tasks"]}
		stored = frappe.db.sql(f"select * from `{flow.TASKS}` where project = %s order by id", p["id"])
		seq = self.changes()["seq"]
		self.assertEqual(self.ok("GET", "flow/summary", query={"day": day()})["open"], len(tasks))

		self.assertTrue(self.ok("PATCH", f"flow/projects/{p['id']}", {"archived": True})["archived"])
		self.assertEqual([t["id"] for t in self.changes()["tasks"]], [free["id"]])
		self.assertEqual(self.changes(seq)["tasks"], [], "archiving sends no task again")
		self.assertEqual(
			self.ok("GET", "flow/summary", query={"day": day()}), {"open": 1, "done": 0, "earlier": 0}
		)
		search = "flow/tasks/search"
		for state in ("open", "done"):
			found = self.ok("POST", search, {"state": state, "text": "In "})["tasks"]
			self.assertFalse(ids & {t["id"] for t in found}, state)
		inside = [
			t
			for state in ("open", "done")
			for t in self.ok("POST", search, {"state": state, "project": p["id"]})["tasks"]
		]
		self.assertEqual({t["id"]: t for t in inside}, {i: before[i] for i in ids}, "all kept as they were")
		self.assertEqual(
			frappe.db.sql(f"select * from `{flow.TASKS}` where project = %s order by id", p["id"]), stored
		)

		away = self.changes()["seq"]
		self.ok("PATCH", f"flow/projects/{p['id']}", {"archived": False})
		self.assertEqual({t["id"]: t for t in self.changes()["tasks"]}, before)
		self.assertEqual(
			{t["id"]: t for t in self.changes(away)["tasks"]}, {i: before[i] for i in ids}, "sent again"
		)
		now = self.changes()["seq"]
		self.ok("PATCH", f"flow/projects/{p['id']}", {"name": "Renamed"})
		self.assertEqual(self.changes(now)["tasks"], [], "only bringing it back sends them")

	def test_an_archived_shared_project_rests_for_everyone(self):
		given_to = self.user("fgiven", apps=("flow",))
		stranger = self.user("fstranger", apps=("flow",))
		p = self.project(members=[self.account(self.other)])
		mine = self.task("Mine", project=p["id"], assignees=[self.account(given_to)], scheduled_on=day())
		theirs = self.task("Theirs", user=self.other, project=p["id"], day_on=day())
		path, search = f"flow/projects/{p['id']}", {"state": "open", "project": p["id"]}
		everyone = {
			self.me: {mine["id"], theirs["id"]},
			self.other: {mine["id"], theirs["id"]},
			given_to: {mine["id"]},
		}
		self.refused(403, "read_only", "PATCH", path, {"archived": True}, given_to)
		at = {u: self.changes(user=u)["seq"] for u in everyone}
		self.ok("PATCH", path, {"archived": True})
		for user, ids in everyone.items():
			self.assertEqual(self.changes(user=user)["tasks"], [])
			self.assertTrue(self.changes(at[user], user)["projects"][0]["archived"])
			self.assertEqual(
				{t["id"] for t in self.ok("POST", "flow/tasks/search", search, user)["tasks"]}, ids, user
			)
			self.assertEqual(self.ok("GET", "flow/summary", user=user, query={"day": day()})["open"], 0)
		self.assertEqual(self.ok("POST", "flow/tasks/search", search, stranger)["tasks"], [])
		# Someone added meanwhile reads them inside it, and receives them with everyone once it is back.
		new = self.user("fnew", apps=("flow",))
		cursor = self.changes(user=new)["seq"]
		self.ok("PATCH", path, {"members": [self.account(self.other), self.account(new)]})
		self.assertEqual(self.changes(cursor, new)["tasks"], [])
		self.assertEqual(len(self.ok("POST", "flow/tasks/search", search, new)["tasks"]), 2)
		cursor = self.changes()["seq"]
		self.ok("PATCH", path, {"archived": False})
		for user, ids in {**everyone, new: {mine["id"], theirs["id"]}}.items():
			self.assertEqual({t["id"] for t in self.changes(cursor, user)["tasks"]}, ids)
		self.assertEqual(self.changes(user=stranger)["projects"], [])

	def test_an_open_sprint_keeps_its_project_from_being_archived(self):
		p = self.project()
		path = f"flow/projects/{p['id']}"
		one, two, three = (self.task(n, project=p["id"]) for n in ("One", "Two", "Three"))
		past = self.running()
		self.ok("POST", f"flow/sprints/{past['id']}/tasks", {"add": [one["id"], two["id"]]})
		result = self.ok("POST", f"flow/sprints/{past['id']}/end")
		s, d = self.running(), self.draft()
		self.ok("POST", f"flow/sprints/{s['id']}/tasks", {"add": [one["id"], two["id"]]})
		self.ok("POST", f"flow/sprints/{d['id']}/tasks", {"add": [three["id"]]})
		self.ok("PATCH", f"flow/tasks/{two['id']}", {"done": True})
		before = {t["id"]: t for t in self.changes()["tasks"]}
		for _ in range(2):  # a device may send it twice
			self.refused(409, "project_in_sprint", "PATCH", path, {"archived": True, "name": "Other"})
		held = self.ok("GET", f"{path}/sprints")["sprints"]
		self.assertEqual(
			[(x["sprint"]["id"], x["state"], x["person"], x["tasks"]) for x in held],
			[(s["id"], "active", None, 2), (d["id"], "draft", None, 1)],
			"a finished task holds it back too",
		)
		self.assertEqual({t["id"]: t for t in self.changes()["tasks"]}, before, "nothing was changed")
		self.assertEqual(
			[(x["name"], x["archived"]) for x in self.changes()["projects"]], [(p["name"], False)]
		)
		self.ok("PATCH", path, {"name": p["name"], "color": "pink"})  # everything else is possible
		# The running one is ended, the task is taken out of the draft.
		self.ok("POST", f"flow/sprints/{s['id']}/end")
		self.refused(409, "project_in_sprint", "PATCH", path, {"archived": True})
		self.ok("PATCH", f"flow/tasks/{three['id']}", {"sprint": None})
		self.assertEqual(self.ok("GET", f"{path}/sprints"), {"sprints": []})
		self.ok("PATCH", path, {"archived": True})
		self.assertEqual(self.changes()["tasks"], [])
		again = self.ok("GET", f"flow/sprints/{past['id']}/result")
		self.assertEqual(again["sprint"], result["sprint"])
		self.assertEqual([t["title"] for t in again["tasks"]], [t["title"] for t in result["tasks"]])
		ended = self.ok("GET", f"flow/sprints/{s['id']}/result")
		self.assertEqual((ended["sprint"]["total"], ended["sprint"]["done"]), (2, 1))
		self.assertFalse(any(t["open"] for t in ended["tasks"]), "none can be carried over")
		# No sprint takes a task of an archived project, and none in a sprint enters it.
		add = f"flow/sprints/{d['id']}/tasks"
		late = self.task("Late", project=p["id"], sprint=d["id"])
		self.assertIsNone(late["sprint"])
		self.refused(409, "project_archived", "POST", add, {"add": [late["id"]]})
		self.refused(409, "project_archived", "PATCH", f"flow/tasks/{late['id']}", {"sprint": d["id"]})
		inside = self.task("Planned", sprint=d["id"])
		self.refused(409, "project_archived", "PATCH", f"flow/tasks/{inside['id']}", {"project": p["id"]})
		self.ok("PATCH", f"flow/tasks/{inside['id']}", {"project": p["id"], "sprint": None})
		# Back: every task, in no open sprint.
		self.ok("PATCH", path, {"archived": False})
		back = {t["id"]: t for t in self.changes()["tasks"]}
		self.assertEqual(set(back), {*before, late["id"], inside["id"]})
		self.assertFalse({t["sprint"] for t in back.values()} & {d["id"]})
		self.assertEqual(self.ok("GET", f"{path}/sprints"), {"sprints": []})

	def test_a_sprint_that_is_over_or_deleted_holds_nothing_back(self):
		p = self.project()
		path = f"flow/projects/{p['id']}"
		s, d = self.running(), self.draft()
		task = self.task("Old", project=p["id"], sprint=s["id"])
		gone = self.task("Deleted", project=p["id"], sprint=d["id"])
		self.ok("DELETE", f"flow/tasks/{gone['id']}", status=204)
		self.refused(409, "project_in_sprint", "PATCH", path, {"archived": True})
		frappe.db.sql(
			f"update `{flow.SPRINTS}` set ends_at = %s where id = %s",
			(utcnow() - dt.timedelta(minutes=1), s["id"]),
		)
		self.ok("PATCH", path, {"archived": True})
		result = self.ok("GET", f"flow/sprints/{s['id']}/result")
		self.assertEqual([t["id"] for t in result["tasks"]], [task["id"]], "ended with its task")
		flow.set_deleted(self.me, gone["id"], False)
		self.ok("PATCH", path, {"archived": False})
		self.assertEqual({t["id"]: t["sprint"] for t in self.changes()["tasks"]}[gone["id"]], None)

	def test_somebody_elses_sprint_holds_it_back_without_being_shown(self):
		stranger = self.user("fstranger", apps=("flow",))
		p = self.project(members=[self.account(self.other)])
		path = f"flow/projects/{p['id']}"
		task = self.task("Theirs", user=self.other, project=p["id"])
		theirs = {"id": uid()}
		body = {**theirs, "starts_on": day(), "ends_on": day(6), "time_zone": "UTC", "name": "Private"}
		self.ok("POST", "flow/sprints", body, self.other, status=201)
		self.ok("POST", f"flow/sprints/{theirs['id']}/start", {}, self.other)
		self.ok("POST", f"flow/sprints/{theirs['id']}/tasks", {"add": [task["id"]]}, self.other)
		self.refused(409, "project_in_sprint", "PATCH", path, {"archived": True})
		[held] = self.ok("GET", f"{path}/sprints")["sprints"]
		self.assertEqual(
			(held["sprint"], held["person"]["id"], held["state"], held["tasks"]),
			(None, self.account(self.other), "active", 1),
		)
		self.refused(403, "read_only", "GET", f"{path}/sprints", user=self.other)
		self.refused(404, "not_found", "GET", f"{path}/sprints", user=stranger)
		self.ok("POST", f"flow/sprints/{theirs['id']}/tasks", {"remove": [task["id"]]}, self.other)
		self.ok("PATCH", path, {"archived": True})

	def test_restoring_follows_todays_rules_and_can_be_repeated(self):
		p = self.project()
		path = f"flow/projects/{p['id']}"
		self.task("Was for that day", project=p["id"], day_on=day(-2))
		self.task("Late", project=p["id"], scheduled_on=day(-1))
		self.task("Due today by now", project=p["id"], scheduled_on=day())
		done = self.task("Finished", project=p["id"])
		self.ok("PATCH", f"flow/tasks/{done['id']}", {"done": True})
		before = self.changes()["tasks"]
		for _ in range(2):
			for archived in (True, True, False, False):  # a device may send each twice
				self.ok("PATCH", path, {"archived": archived})
		self.assertEqual(self.changes()["tasks"], before)
		self.assertEqual(
			self.ok("GET", "flow/summary", query={"day": day()}), {"open": 1, "done": 0, "earlier": 2}
		)

	def test_a_large_archived_project_is_read_in_pages(self):
		p = self.project()
		now = utcnow()
		seq = collab.next_seq("flow")
		for start in range(0, 6000, 1000):
			values = [
				(uid(), self.me, f"T{n}", p["id"], now if n % 2 else None, now, now, seq)
				for n in range(start, start + 1000)
			]
			frappe.db.sql(
				f"""insert into `{flow.TASKS}` (id, owner_user, title, project, done_at, created, updated, seq)
				values {", ".join(["(%s, %s, %s, %s, %s, %s, %s, %s)"] * len(values))}""",
				[v for row in values for v in row],
			)
		self.ok("PATCH", f"flow/projects/{p['id']}", {"archived": True})
		self.task("Still possible")
		start = utcnow()
		self.assertEqual(len(self.changes()["tasks"]), 1)
		print("changes beside 6,000 archived tasks:", (utcnow() - start).total_seconds())
		seen, after = set(), None
		for _ in range(30):
			page = self.ok(
				"POST",
				"flow/tasks/search",
				{"state": "open", "project": p["id"], "limit": 100, **({"after": after} if after else {})},
			)
			seen |= {t["id"] for t in page["tasks"]}
			after = page["next"]
		self.assertEqual((len(seen), after), (3000, None))

	def test_account_deletion_removes_everything(self):
		s = self.running()
		self.task(sprint=s["id"], project=self.project()["id"])
		self.ok("POST", f"flow/sprints/{s['id']}/end")
		self.task("Kept", self.other)
		flow.purge_account(self.me)
		for table in (flow.TASKS, flow.PROJECTS, flow.SPRINTS):
			self.assertEqual(
				frappe.db.sql(f"select count(*) from `{table}` where owner_user = %s", self.me)[0][0], 0
			)
		self.assertEqual(
			frappe.db.sql(f"select count(*) from `{flow.RESULTS}` where sprint = %s", s["id"])[0][0], 0
		)
		self.assertEqual(len(self.changes(user=self.other)["tasks"]), 1)
		self.assertFalse(accounts.access(make_user("fnew"))["apps"]["flow"], "no automatic grant")
