"""Statuses, conversations and files of a task (D-208)."""

import base64
import datetime as dt
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

import frappe
from cloudy_core.api.router import ApiError
from cloudy_core.collab import utcnow
from cloudy_core.identity import accounts
from cloudy_core.storage import engine
from cloudy_core.tests.utils import call
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from cloudy_flow import activity, flow
from cloudy_flow.tests import test_flow
from cloudy_flow.tests.test_flow import day, uid

GB = 1_000_000_000


class TestActivity(test_flow.TestFlow):
	def setUp(self):
		super().setUp()
		self.third = self.user("fthird", apps=("flow",))
		# In-process requests have no signed-in device: the accounts' own session number.
		signed_in = patch("cloudy_core.api.storage._device_epoch", return_value=(None, 1))
		signed_in.start()
		self.addCleanup(signed_in.stop)
		self.before = frappe.db.sql(f"select * from `{flow.STATUSES}`", as_dict=True)
		# The test site has no transfer service: a key of its own, as in Core's storage tests.
		frappe.local.conf.cloudy_transfer_signing_key = base64.b64encode(
			Ed25519PrivateKey.generate().private_bytes_raw()
		).decode()
		engine.report_volume(
			{
				"ready": True,
				"writable": True,
				"total_bytes": 1000 * GB,
				"free_bytes": 500 * GB,
				"floor_bytes": 50 * GB,
				"storage_id": "test",
				"fs_uuid": "test",
			}
		)
		frappe.db.commit()

	def tearDown(self):
		frappe.db.rollback()
		frappe.db.sql(f"delete from `{flow.STATUSES}`")
		for row in self.before:
			flow._insert(flow.STATUSES, row)
		frappe.db.commit()
		super().tearDown()
		frappe.db.delete("Cloudy Storage Volume", "primary")
		frappe.db.commit()
		frappe.local.conf.pop("cloudy_transfer_signing_key", None)

	def shared(self, *people, user=None, **fields):
		return self.task(
			"Shared", user, assignees=[self.account(p) for p in people or (self.other,)], **fields
		)

	def say(self, task, text="Hello", user=None, **fields):
		return self.ok(
			"POST", f"flow/tasks/{task['id']}/messages", {"id": uid(), "text": text, **fields}, user, 201
		)

	def talk(self, task, user=None, **query):
		status, out = call("GET", f"flow/tasks/{task['id']}/activity", query={k: str(v) for k, v in query.items()},
			as_user=user or self.me)  # fmt: skip
		self.assertEqual(status, 200, out)
		return out

	def begin(
		self, task, user=None, name="plan.pdf", kind="application/pdf", sha="a" * 64, id=None, size=1000
	):
		body = {"id": id or uid(), "filename": name, "size": size, "content_type": kind, "sha256": sha}
		return body["id"], self.ok("POST", f"flow/tasks/{task['id']}/attachments", body, user)

	def finish(self, up, sha="a" * 64, size=1000):
		engine.open_upload(up["upload_id"], size)
		engine.check_upload(up["upload_id"])
		intent = engine.intent(up["upload_id"], size, sha, False)
		done = engine.commit(up["upload_id"], intent["blob_id"])
		frappe.db.commit()
		return done, intent

	def file(self, task, user=None, **options):
		id, up = self.begin(task, user, **options)
		if up["status"] == "ticketed":
			self.finish(up, options.get("sha", "a" * 64))
		return id

	def opens(self, ref, user) -> bool:
		"""What the transfer service asks before it serves a byte."""
		key = frappe.db.sql(
			"select b.object_key from `tabCloudy Object Ref` r join `tabCloudy Blob` b on b.name = r.`blob` where r.name = %s",
			ref)[0][0]  # fmt: skip
		try:
			engine.check_access(ref, key, user, "", int(accounts.get_account(user).session_epoch or 0))
			return True
		except ApiError:
			return False

	# --- statuses ---

	def test_default_statuses_and_a_new_task(self):
		got = self.changes()
		self.assertEqual(
			[s["id"] for s in got["statuses"]], ["todo", "doing", "waiting", "hold", "blocked", "done"]
		)
		self.assertEqual(self.task()["status"], "todo")
		self.assertEqual(self.task(status="waiting")["status"], "waiting")
		self.assertEqual(
			self.task(status="no-longer-there")["status"], "todo", "written offline: the task is kept"
		)
		done = self.task(status="done")
		self.assertTrue(done["done_at"])
		self.assertEqual(done["status"], "done")

	def test_status_and_completion_are_one_thing(self):
		t = self.task(priority=2, day_on=day())
		path = f"flow/tasks/{t['id']}"
		got = self.ok("PATCH", path, {"status": "waiting"})
		self.assertEqual(
			(got["status"], got["done_at"], got["priority"], got["day_on"]), ("waiting", None, 2, day())
		)
		got = self.ok("PATCH", path, {"done": True})
		self.assertEqual((got["status"], bool(got["done_at"])), ("done", True), "the circle completes")
		got = self.ok("PATCH", path, {"done": False})
		self.assertEqual((got["status"], got["done_at"]), ("waiting", None), "back where it was")
		got = self.ok("PATCH", path, {"status": "done"})
		self.assertTrue(got["done_at"], "the selector completes too")
		got = self.ok("PATCH", path, {"status": "doing"})
		self.assertEqual((got["status"], got["done_at"]), ("doing", None), "another status reopens")
		self.refused(409, "status_gone", "PATCH", path, {"status": "nothing"})
		self.assertEqual(
			[e["kind"] for e in self.talk(t)["entries"]], ["status", "done", "reopened", "done", "reopened"]
		)
		self.ok("PATCH", path, {"status": "doing"})
		self.assertEqual(len(self.talk(t)["entries"]), 5, "nothing changed, nothing is noted")

	def test_when_it_was_completed(self):
		t = self.task(note="Two rooms")
		path = f"flow/tasks/{t['id']}"
		now = flow.utcnow()
		first = self.ok("PATCH", path, {"done": True})
		self.ok("PATCH", path, {"done": False})
		again = self.ok("PATCH", path, {"done": True, "done_at": first["done_at"]})
		self.assertEqual(again["done_at"], first["done_at"], "undoing a reopening gives back its time")
		self.assertEqual((again["note"], again["title"]), (t["note"], t["title"]))
		for said in ("2999-01-01T00:00:00Z", "2001-01-01T00:00:00Z", "yesterday", ""):
			self.ok("PATCH", path, {"done": False})
			got = dt.datetime.fromisoformat(
				self.ok("PATCH", path, {"done": True, "done_at": said})["done_at"]
			)
			got = got.replace(tzinfo=None)
			self.assertTrue(now - dt.timedelta(minutes=1) <= got <= flow.utcnow(), said)

	def test_sprint_counts_completion_whatever_way_it_is_said(self):
		s = self.running()
		a, b = self.task(sprint=s["id"]), self.task(sprint=s["id"], status="blocked")
		self.ok("PATCH", f"flow/tasks/{a['id']}", {"status": "done"})
		self.ok("PATCH", f"flow/tasks/{b['id']}", {"done": True})
		self.ok("PATCH", f"flow/tasks/{b['id']}", {"done": False})
		got = self.ok("POST", f"flow/sprints/{s['id']}/end")
		self.assertEqual((got["sprint"]["total"], got["sprint"]["done"]), (2, 1))

	def test_only_the_tasks_people_change_its_status(self):
		t = self.shared()
		self.assertEqual(
			self.ok("PATCH", f"flow/tasks/{t['id']}", {"status": "doing"}, self.other)["status"], "doing"
		)
		self.assertEqual(self.changes()["tasks"][0]["status"], "doing")
		self.refused(404, "not_found", "PATCH", f"flow/tasks/{t['id']}", {"status": "hold"}, self.third)

	def test_administrators_shape_the_list(self):
		boss = self.user("fboss", apps=("flow",), admin=True)
		new = {"id": uid(), "name": "To review", "color": "pink"}
		self.refused(403, "admin_required", "POST", "flow/statuses", new)
		cursor = self.changes()["seq"]
		got = self.ok("POST", "flow/statuses", new, boss, 201)["statuses"]
		self.assertEqual([s["id"] for s in got][-2:], [new["id"], "done"], "before Completed")
		self.assertEqual(
			len(self.ok("POST", "flow/statuses", new, boss, 201)["statuses"]), 7, "sent twice, once there"
		)
		after = self.changes(cursor)
		self.assertGreater(after["seq"], cursor)
		self.assertIn("To review", [s["name"] for s in after["statuses"]])
		t = self.task(status=new["id"])
		self.assertEqual(t["status"], new["id"])
		got = self.ok("PATCH", f"flow/statuses/{new['id']}", {"name": "Review", "color": "cyan"}, boss)[
			"statuses"
		]
		self.assertIn({"id": new["id"], "name": "Review", "color": "cyan"}, got)
		self.refused(400, "validation_error", "PATCH", f"flow/statuses/{new['id']}", {"name": ""}, boss)
		self.ok("PATCH", "flow/statuses/doing", {"name": "Started"}, boss)
		got = self.ok("PATCH", "flow/statuses/doing", {"name": None}, boss)["statuses"]
		self.assertIsNone(next(s for s in got if s["id"] == "doing")["name"], "its own name again")
		got = self.ok("POST", "flow/statuses/order", {"ids": ["done", "blocked"]}, boss)["statuses"]
		self.assertEqual([s["id"] for s in got][:3], ["done", "blocked", "todo"])
		for path, body in (("PATCH", {"name": "x"}), ("DELETE", None)):
			self.refused(403, "admin_required", path, f"flow/statuses/{new['id']}", body)
		self.refused(403, "admin_required", "POST", "flow/statuses/order", {"ids": []})
		self.refused(409, "status_required", "DELETE", "flow/statuses/done", None, boss)
		cursor = self.changes()["seq"]
		self.ok("DELETE", f"flow/statuses/{new['id']}", None, boss)
		self.assertEqual([(x["id"], x["status"]) for x in self.changes(cursor)["tasks"]], [(t["id"], "todo")])
		flow.ensure_tables()
		self.ok("DELETE", "flow/statuses/hold", None, boss)
		flow.ensure_tables()
		self.assertNotIn("hold", [s["id"] for s in flow.statuses()], "removed stays removed after an update")

	# --- conversation ---

	def test_a_conversation_between_the_tasks_people(self):
		t = self.shared(note="The note stays apart")
		cursor = self.changes(user=self.other)["seq"]
		self.say(t, "  Shall we start?\nTomorrow  ")
		got = self.changes(cursor, self.other)["tasks"]
		self.assertEqual(
			[(x["id"], x["messages"], x["note"]) for x in got], [(t["id"], 1, "The note stays apart")]
		)
		self.assertGreater(got[0]["activity"], cursor)
		self.say(t, "Yes", self.other)
		mine, theirs = self.talk(t)["entries"], self.talk(t, self.other)["entries"]
		self.assertEqual([e["text"] for e in mine], ["Shall we start?\nTomorrow", "Yes"])
		self.assertEqual([e["author"]["me"] for e in mine], [True, False])
		self.assertEqual([e["author"]["me"] for e in theirs], [False, True])
		self.assertTrue(mine[1]["author"]["name"] and mine[1]["at"].endswith("Z"))
		self.assertNotIn("@", str(mine), "nobody's address")
		self.refused(
			400, "validation_error", "POST", f"flow/tasks/{t['id']}/messages", {"id": uid(), "text": "  "}
		)

	def test_nobody_else_reads_or_writes(self):
		t = self.shared()
		self.say(t)
		path = f"flow/tasks/{t['id']}"
		self.refused(404, "not_found", "GET", f"{path}/activity", user=self.third)
		self.refused(404, "not_found", "POST", f"{path}/messages", {"id": uid(), "text": "x"}, self.third)
		self.refused(
			404,
			"not_found",
			"POST",
			f"{path}/attachments",
			{"id": uid(), "filename": "x", "size": 1},
			self.third,
		)
		self.ok("PATCH", path, {"assignees": [self.account(self.third)]})
		self.refused(404, "not_found", "GET", f"{path}/activity", user=self.other)
		kinds = [(e["kind"], [p["id"] for p in e["people"]]) for e in self.talk(t, self.third)["entries"]]
		self.assertEqual(kinds, [("message", []), ("assigned", [self.account(self.third)]),
			("unassigned", [self.account(self.other)])])  # fmt: skip

	def test_a_message_sent_again_exists_once(self):
		t = self.shared()
		body = {"id": uid(), "text": "Only once"}
		for _ in range(3):
			self.ok("POST", f"flow/tasks/{t['id']}/messages", body, status=201)
		self.assertEqual(len(self.talk(t)["entries"]), 1)
		self.refused(409, "id_taken", "POST", f"flow/tasks/{t['id']}/messages", body, self.other)
		site, me, path = frappe.local.site, self.me, f"flow/tasks/{t['id']}/messages"
		body = {"id": uid(), "text": "At the same time"}

		def send(_):
			frappe.init(site)
			frappe.connect()
			try:
				status, _out = call("POST", path, body, as_user=me)
				frappe.db.commit()
				return status
			finally:
				frappe.destroy()

		with ThreadPoolExecutor(4) as pool:
			self.assertEqual(set(pool.map(send, range(4))), {201})
		frappe.db.commit()
		self.assertEqual([e["text"] for e in self.talk(t)["entries"]], ["Only once", "At the same time"])
		self.assertEqual(self.changes()["tasks"][0]["messages"], 2)

	def test_pages_and_deleting_ones_own(self):
		t = self.shared()
		sent = [self.say(t, f"Line {n}") for n in range(5)]
		page = self.talk(t, limit=2)
		self.assertEqual(([e["text"] for e in page["entries"]], page["more"]), (["Line 3", "Line 4"], True))
		page = self.talk(t, limit=5, before=page["entries"][0]["seq"])
		self.assertEqual(
			([e["text"] for e in page["entries"]], page["more"]), (["Line 0", "Line 1", "Line 2"], False)
		)
		path = f"flow/tasks/{t['id']}/messages/{sent[0]['id']}"
		self.refused(403, "read_only", "DELETE", path, user=self.other)
		for _ in range(2):
			self.ok("DELETE", path, status=204)
		self.assertEqual(len(self.talk(t, self.other)["entries"]), 4)
		self.refused(404, "not_found", "POST", f"{path}/restore", user=self.other)
		self.ok("POST", f"{path}/restore", status=204)
		self.assertEqual(self.talk(t)["entries"][0]["text"], "Line 0", "in its place")

	# --- files ---

	def test_a_file_is_open_to_the_tasks_people_and_only_them(self):
		t = self.shared()
		id, up = self.begin(t, self.other, "Photo.jpg", "image/jpeg")
		self.assertEqual(up["status"], "ticketed")
		message = {"id": uid(), "attachments": [id]}
		path = f"flow/tasks/{t['id']}/messages"
		self.refused(409, "attachment_not_ready", "POST", path, message, self.other)
		done, intent = self.finish(up)
		ref = done["ref_id"]
		self.assertTrue(intent["object_path"].startswith("objects/"), "never in the photo library's folders")
		self.assertTrue(self.opens(ref, self.other))
		self.assertFalse(self.opens(ref, self.me), "not before the message is sent")
		self.refused(409, "attachment_not_ready", "POST", path, message)  # somebody else's file
		self.ok("POST", path, message, self.other, 201)
		got = self.talk(t)["entries"][0]["attachments"][0]
		self.assertEqual((got["id"], got["filename"], got["size"]), (id, "Photo.jpg", 1000))
		self.assertTrue(
			self.ok("POST", f"flow/attachments/{id}/download")["url"].startswith("/transfer/download/")
		)
		self.refused(404, "not_found", "POST", f"flow/attachments/{id}/download", user=self.third)
		self.refused(404, "not_found", "GET", f"flow/attachments/{id}/content", user=self.third)
		self.assertEqual([self.opens(ref, u) for u in (self.me, self.other, self.third)], [True, True, False])
		# The general routes do not know it, even for the person who sent it.
		for method, where in (("GET", ""), ("DELETE", ""), ("POST", "/download"), ("GET", "/content")):
			self.refused(404, "not_found", method, f"storage/refs/{ref}{where}", user=self.other)
		self.assertNotIn(ref, str(self.ok("GET", "storage/refs", user=self.other)))
		with self.assertRaises(ApiError):
			engine.copy_ref(self.other, ref, "drive")
		# Taken off the task: the links they already hold stop, for their own file too.
		self.ok("PATCH", f"flow/tasks/{t['id']}", {"assignees": []})
		self.assertEqual([self.opens(ref, u) for u in (self.me, self.other)], [True, False])
		self.refused(404, "not_found", "POST", f"flow/attachments/{id}/download", user=self.other)

	def test_members_of_the_project_talk_and_open_files(self):
		p = self.ok("POST", "flow/projects", {"id": uid(), "name": "Garden",
			"members": [accounts.get_account(self.other).name]}, status=201)  # fmt: skip
		t = self.task(project=p["id"])
		id = self.file(t)
		self.say(t, "The plan", attachments=[id])
		ref = frappe.db.sql(f"select ref from `{activity.FILES}` where id = %s", id)[0][0]
		self.say(t, "Thank you", user=self.other)
		self.assertEqual(len([e for e in self.talk(t)["entries"] if e["kind"] == "message"]), 2)
		self.assertEqual([self.opens(ref, u) for u in (self.me, self.other, self.third)], [True, True, False])
		self.refused(404, "not_found", "GET", f"flow/tasks/{t['id']}/activity", user=self.third)
		# No longer a member: neither the conversation nor the links already given.
		self.ok("PATCH", f"flow/projects/{p['id']}", {"members": []})
		self.assertEqual([self.opens(ref, u) for u in (self.me, self.other)], [True, False])
		self.refused(404, "not_found", "GET", f"flow/tasks/{t['id']}/activity", user=self.other)
		self.refused(404, "not_found", "POST", f"flow/attachments/{id}/download", user=self.other)

	def test_a_file_does_not_appear_in_drive_or_lens(self):
		t = self.task()
		me = self.me
		before = [frappe.db.count(d) for d in ("Drive Node", "Lens Asset")]
		self.say(t, None, attachments=[self.file(t, name="IMG.heic", kind="image/heic")])
		self.assertEqual([frappe.db.count(d) for d in ("Drive Node", "Lens Asset")], before)
		self.assertEqual(frappe.db.get_value("Cloudy Object Ref", {"user": me}, "app"), "flow")
		use = engine.usage_by_app(me)
		self.assertEqual(
			(use["flow"], use["drive"], use["lens"], use["other"], use["logical"]["flow"]),
			(1000, 0, 0, 0, 1000),
		)
		self.assertEqual(engine.usage(me)["used_bytes"], 1000, "counts for whoever sent it")

	def test_an_upload_repeated_or_already_stored(self):
		t = self.shared()
		id, first = self.begin(t)
		_, second = self.begin(t, id=id)
		self.assertNotEqual(first["upload_id"], second["upload_id"])
		with self.assertRaises(ApiError):
			engine.open_upload(first["upload_id"], 1000)
		frappe.db.rollback()
		self.finish(second)
		self.assertEqual(self.begin(t, id=id)[1], {"status": "completed"}, "its answer was lost")
		self.assertEqual(self.begin(t)[1], {"status": "completed"}, "the same bytes are not sent twice")
		self.assertEqual(
			self.begin(t, self.other)[1]["status"], "ticketed", "never told that others have them"
		)
		self.refused(409, "id_taken", "POST", f"flow/tasks/{t['id']}/attachments",
			{"id": id, "filename": "x", "size": 1}, self.other)  # fmt: skip

	def test_taken_off_the_task_while_sending(self):
		t = self.shared()
		_, up = self.begin(t, self.other)
		self.ok("PATCH", f"flow/tasks/{t['id']}", {"assignees": []})
		with self.assertRaises(ApiError):
			self.finish(up)
		frappe.db.rollback()
		self.assertFalse(frappe.db.exists("Cloudy Object Ref", {"user": self.other}))

	def test_deleting_and_freeing_files(self):
		t = self.shared()
		kept = self.say(t, None, attachments=[self.file(t)])
		gone = self.say(t, None, attachments=[self.file(t, sha="b" * 64)])
		unsent = self.file(t, sha="c" * 64)
		dropped = self.file(t, sha="d" * 64)
		self.ok("DELETE", f"flow/attachments/{dropped}", status=204)
		self.ok("DELETE", f"flow/attachments/{kept['attachments'][0]['id']}", status=204)  # sent: stays
		refs = dict(frappe.db.sql(f"select id, ref from `{activity.FILES}` where user = %s", self.me))
		lost = refs[gone["attachments"][0]["id"]]
		self.ok("DELETE", f"flow/tasks/{t['id']}/messages/{gone['id']}", status=204)
		self.assertFalse(self.opens(lost, self.me), "closed at once")
		activity.release()
		frappe.db.commit()
		self.assertTrue(frappe.db.exists("Cloudy Object Ref", lost), "kept while it can be restored")
		self.assertFalse(frappe.db.exists("Cloudy Object Ref", refs[dropped]))
		old = utcnow() - dt.timedelta(days=31)
		frappe.db.sql(f"update `{activity.MESSAGES}` set deleted_at = %s where id = %s", (old, gone["id"]))
		frappe.db.sql(f"update `{activity.FILES}` set created = %s where id = %s", (old, unsent))
		flow.daily()
		frappe.db.commit()
		activity.release()
		left = refs[kept["attachments"][0]["id"]]
		self.assertEqual(frappe.get_all("Cloudy Object Ref", {"user": self.me}, pluck="name"), [left])
		self.assertEqual(engine.usage(self.me)["used_bytes"], 1000, "their space is free again")
		self.ok("DELETE", f"flow/tasks/{t['id']}", status=204)
		self.assertFalse(self.opens(left, self.other))
		self.ok("POST", f"flow/tasks/{t['id']}/restore")
		self.assertTrue(self.opens(left, self.other), "a restored task has its files")
		self.ok("DELETE", f"flow/tasks/{t['id']}", status=204)
		frappe.db.sql(f"update `{flow.TASKS}` set updated = %s where id = %s", (old, t["id"]))
		flow.daily()
		frappe.db.commit()
		activity.release()
		self.assertFalse(frappe.db.exists("Cloudy Object Ref", {"user": self.me}))
		self.assertEqual(
			frappe.db.sql(f"select count(*) from `{activity.MESSAGES}` where task = %s", t["id"])[0][0], 0
		)

	def test_account_deletion_takes_what_the_person_wrote(self):
		t = self.shared()
		self.say(t, "Mine")
		self.say(t, "Theirs", self.other, attachments=[self.file(t, self.other)])
		own = self.shared(self.me, user=self.other)
		self.say(own, None, attachments=[self.file(own, sha="e" * 64)])
		flow.purge_account(self.other)
		frappe.db.commit()
		self.assertEqual([e["text"] for e in self.talk(t)["entries"]], ["Mine"])
		self.assertEqual(next(x for x in self.changes()["tasks"] if x["id"] == t["id"])["messages"], 1)
		activity.release()
		self.assertFalse(
			frappe.db.exists("Cloudy Object Ref", {"user": self.me}), "sent in a task that is gone"
		)


# The inherited tests already run in test_flow.
for name in [n for n in dir(test_flow.TestFlow) if n.startswith("test_")]:
	setattr(TestActivity, name, None)
del name
