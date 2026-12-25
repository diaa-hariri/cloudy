"""Translation across the four apps (D-216). It lives with Flow, the app with the most kinds of records; the engine is
played by the test, so these are the rules around it and not its wording."""

import uuid

import frappe
from cloudy_core import apps, translation
from cloudy_core.identity import accounts
from cloudy_core.tests.utils import call, cleanup, make_user, purge_test_app_data
from cloudy_core.translation import TABLE, jobs
from frappe.tests import IntegrationTestCase

ON = ("flow", "basket", "agenda", "tempo")
DISK = "شراء قرص صلب جديد"
SAID = {"en": "Buy a new hard drive", "fr": "Acheter un nouveau disque dur"}


def uid() -> str:
	return str(uuid.uuid4())


class TestTranslation(IntegrationTestCase):
	def setUp(self):
		self.were = {a: apps.enabled(a) for a in ON}
		for a in ON:
			apps.set_enabled("Administrator", a, True)
		self.before = translation.settings()
		# Whatever this machine is doing meanwhile.
		self.busy, jobs.busy = jobs.busy, lambda *_: None
		# What the site holds already does not take part in the tests.
		frappe.db.sql(f"delete from `{TABLE}`")
		translation.save_settings({"enabled": True, "paused": False, "history": True, "everyone": True})
		self.owner = make_user("trowner", apps=ON)
		self.other = make_user("trother", apps=ON)
		self.outsider = make_user("trout", apps=ON)
		frappe.db.commit()

	def tearDown(self):
		jobs.busy = self.busy
		frappe.db.rollback()
		purge_test_app_data()
		cleanup()
		frappe.db.sql(f"delete from `{TABLE}`")
		translation.save_settings(self.before)
		for a, on in self.were.items():
			apps.set_enabled("Administrator", a, on)
		frappe.db.commit()

	# --- helpers

	def ok(self, method, route, body=None, user=None, query=None):
		status, answer = call(method, route, body, as_user=user or self.owner, query=query)
		self.assertLess(status, 300, answer)
		return answer

	def task(self, title=DISK, user=None, **extra):
		return self.ok("POST", "flow/tasks", {"id": uid(), "title": title, **extra}, user=user)

	def claim(self, **extra):
		body = {"worker": "test", "contract": 1, "tasks": ["translate"], "ready": True, "stats": {}, **extra}
		return jobs.claim(body)

	def answer(self, job, lang="ar", texts=None, **extra):
		texts = SAID if texts is None else texts
		return jobs.report(
			{
				"id": job["id"],
				"lease": job["lease"],
				"lang": lang,
				"texts": texts,
				"model": "m",
				"ms": 5,
				**extra,
			}
		)

	def finish(self, lang="ar", texts=None):
		job = self.claim()["jobs"][0]
		self.assertTrue(self.answer(job, lang, texts)["accepted"])
		return job

	def shown(self, task_id, user=None, since=None):
		changes = self.ok("GET", "flow/changes", user=user, query={"since": str(since)} if since else None)
		return next((t for t in changes["tasks"] if t["id"] == task_id), None)

	# --- the life of a translation

	def test_original_is_kept_and_devices_learn_the_translation(self):
		task = self.task()
		self.assertEqual(task["i18n"]["title"]["state"], "pending")
		seq = self.ok("GET", "flow/changes")["seq"]
		job = self.finish()
		self.assertEqual((job["text"], job["hint"]), (DISK, "task"))
		row = self.shown(task["id"], since=seq)
		self.assertEqual(row["title"], DISK, "what was written never changes")
		self.assertEqual(row["i18n"]["title"], {"state": "done", "lang": "ar", "text": SAID})
		self.assertEqual(row["updated_at"], task["updated_at"], "nobody edited it")
		self.assertEqual(self.claim()["jobs"], [], "and nothing is translated twice")

	def test_unchanged_save_keeps_it_and_new_text_replaces_it(self):
		task = self.task()
		self.finish()
		self.ok("PATCH", f"flow/tasks/{task['id']}", {"title": DISK, "priority": 1})
		self.assertEqual(self.shown(task["id"])["i18n"]["title"]["state"], "done")
		self.assertEqual(self.claim()["jobs"], [])
		row = self.ok("PATCH", f"flow/tasks/{task['id']}", {"title": "Acheter du pain"})
		self.assertEqual(row["i18n"]["title"]["text"], {}, "the old translation is gone at once")
		self.finish("fr", {"en": "Buy bread", "ar": "شراء الخبز"})
		view = self.shown(task["id"])["i18n"]["title"]
		self.assertEqual((view["lang"], view["text"]["en"]), ("fr", "Buy bread"))

	def test_late_answer_for_an_older_text_is_dropped(self):
		task = self.task()
		job = self.claim()["jobs"][0]
		self.ok("PATCH", f"flow/tasks/{task['id']}", {"title": "شراء الخبز"})
		self.assertFalse(self.answer(job)["accepted"])
		self.assertEqual(self.shown(task["id"])["i18n"]["title"]["text"], {})
		self.assertEqual(self.claim()["jobs"][0]["text"], "شراء الخبز")

	def test_a_text_changed_behind_its_back_never_shows_the_old_translation(self):
		task = self.task()
		self.finish()
		frappe.db.sql("update flow_task set title = 'شيء آخر' where id = %s", task["id"])
		self.assertNotIn("i18n", self.shown(task["id"]))
		self.assertGreaterEqual(translation.sweep(), 1)
		self.assertEqual(self.claim()["jobs"][0]["text"], "شيء آخر")

	def test_same_words_are_translated_once(self):
		self.task()
		self.finish()
		again = self.task()
		self.assertEqual(again["i18n"]["title"]["text"], SAID)
		self.assertEqual(self.claim()["jobs"], [])
		theirs = self.task(user=self.other)
		self.assertEqual(
			theirs["i18n"]["title"]["state"], "pending", "nobody learns that somebody wrote the same"
		)
		frappe.db.sql(f"delete from `{TABLE}` where item = %s", theirs["id"])
		translation.sweep()
		self.assertEqual(
			self.shown(theirs["id"], self.other)["i18n"]["title"]["state"], "pending", "nor later"
		)

	def test_unbelievable_answers_stay_hidden(self):
		task = self.task("دفع 85.50 CHF للكهرباء")
		self.finish("ar", {"en": "Pay CHF 85.50 for electricity", "fr": "Payer 88.50 CHF pour l'électricité"})
		view = self.shown(task["id"])["i18n"]["title"]
		self.assertEqual(view["text"], {"en": "Pay CHF 85.50 for electricity"}, "another amount is not shown")

	def test_ambiguous_words_follow_what_the_person_writes(self):
		frappe.db.set_value("User", self.owner, "language", "fr")
		self.task("Pain")
		self.assertEqual(self.claim()["jobs"][0]["usually"], "fr", "their account, at first")
		for text in ("Buy milk", "Call Sam", "Feed the cat"):
			self.task(text)
			self.answer(self.claim()["jobs"][0], "en", {"fr": "x", "ar": "س"})
		self.task("Dates")
		self.assertEqual(self.claim()["jobs"][0]["usually"], "en", "then what they write")

	def test_failures_end(self):
		task = self.task()
		for _ in range(translation.MAX_ATTEMPTS):
			job = self.claim()["jobs"][0]
			jobs.report({"id": job["id"], "lease": job["lease"], "error": "not_json"})
		self.assertEqual(self.claim()["jobs"], [], "no endless retries")
		self.assertEqual(self.shown(task["id"])["i18n"]["title"]["state"], "failed")
		self.assertEqual(translation.requeue_failed(), 1)
		self.assertEqual(len(self.claim()["jobs"]), 1)

	def test_a_restarted_worker_goes_on(self):
		self.task()
		lost = self.claim()["jobs"][0]
		self.assertEqual(self.claim()["jobs"], [], "leased")
		again = self.claim(fresh=True)["jobs"][0]
		self.assertEqual(again["text"], lost["text"])
		self.assertFalse(self.answer(lost)["accepted"], "the lost lease no longer counts")
		self.assertTrue(self.answer(again)["accepted"])

	# --- who sees what

	def test_shared_records_and_isolation(self):
		person = accounts.get_account(self.other).name
		task = self.task(assignees=[person])
		self.finish()
		self.assertEqual(self.shown(task["id"], self.other)["i18n"]["title"]["text"], SAID)
		self.assertIsNone(self.shown(task["id"], self.outsider))
		route = f"translation/flow/task/{task['id']}"
		body = {"field": "title", "lang": "fr", "text": "Autre chose"}
		self.assertEqual(call("PUT", route, body, as_user=self.outsider)[0], 404)

	def test_leaving_a_task_hides_its_translation_too(self):
		person = accounts.get_account(self.other).name
		task = self.task(assignees=[person])
		self.finish()
		seq = self.ok("GET", "flow/changes", user=self.other)["seq"]
		self.ok("PATCH", f"flow/tasks/{task['id']}", {"assignees": []})
		gone = self.shown(task["id"], self.other, seq)
		self.assertTrue(gone["deleted"])
		self.assertNotIn("i18n", gone)

	def test_only_for_those_who_want_it(self):
		translation.save_settings({"everyone": False})
		self.task()
		self.assertEqual(self.claim()["jobs"], [], "nobody asked")
		self.ok("PATCH", "account", {"preferences": {"translate": True}}, user=self.other)
		self.assertTrue(self.ok("GET", "session", user=self.other)["translate"])
		self.assertFalse(self.ok("GET", "session", user=self.outsider)["translate"])
		translation.sweep()
		self.assertEqual(self.claim()["jobs"], [], "the other person does not see that task")
		self.task(user=self.other)
		self.assertEqual(len(self.claim()["jobs"]), 1)

	# --- by hand

	def test_correction_is_kept_until_the_original_changes(self):
		task = self.task()
		route = f"translation/flow/task/{task['id']}"
		mine = {"field": "title", "lang": "fr", "text": "Racheter un disque dur"}
		self.assertEqual(call("PUT", route, mine, as_user=self.owner)[1]["code"], "not_translated")
		self.finish()
		self.ok("PUT", route, mine)
		view = self.shown(task["id"])["i18n"]["title"]
		self.assertEqual((view["text"]["fr"], view["manual"]), (mine["text"], ["fr"]))
		self.assertEqual(
			self.task()["i18n"]["title"]["state"], "pending", "a correction stays with its record"
		)
		self.ok("PATCH", f"flow/tasks/{task['id']}", {"title": "شراء الخبز"})
		self.assertEqual(self.shown(task["id"])["i18n"]["title"]["text"], {})
		self.assertEqual(self.ok("POST", route + "/again", {"field": "title"})["state"], "pending")

	# --- the four apps, and only they

	def test_every_app(self):
		wants = {}
		project = self.ok("POST", "flow/projects", {"id": uid(), "name": "ترتيب البيت"})
		wants["project"] = "ترتيب البيت"
		task = self.task("مهمة", note="ملاحظة طويلة")
		self.ok("POST", f"flow/tasks/{task['id']}/messages", {"id": uid(), "text": "رسالة جديدة"})
		self.ok(
			"POST",
			"flow/sprints",
			{
				"id": uid(),
				"name": "أسبوع",
				"starts_on": "2030-01-01",
				"ends_on": "2030-01-07",
				"time_zone": "UTC",
			},
		)
		basket = self.ok("POST", "basket/lists", {"id": uid(), "name": "البقالة"})
		item = {"id": uid(), "name": "خبز", "note": "بدون ملح"}
		self.ok("POST", f"basket/lists/{basket['id']}/items", {"items": [item]})
		event = {
			"id": uid(),
			"title": "طبيب",
			"notes": "الطابق الثالث",
			"location": "شارع",
			"time_zone": "UTC",
		}
		self.ok("POST", "agenda/events", {**event, "start_local": "2030-01-02T10:00"})
		self.ok(
			"POST",
			"tempo/items",
			{"id": uid(), "title": "إيجار", "notes": "البيت", "due": "2030-01-01", "time_zone": "UTC"},
		)
		texts = []
		while found := self.claim()["jobs"]:
			texts.append(found[0]["text"])
			self.answer(found[0], texts={"en": "Said in English", "fr": "Dit en français"})
		expected = [
			"ترتيب البيت",
			"مهمة",
			"ملاحظة طويلة",
			"رسالة جديدة",
			"أسبوع",
			"البقالة",
			"خبز",
			"بدون ملح",
			"طبيب",
		]
		self.assertCountEqual(texts, [*expected, "الطابق الثالث", "إيجار", "البيت"], "and not the place")
		changes = self.ok("GET", "flow/changes")
		for row, field in (
			(next(p for p in changes["projects"] if p["id"] == project["id"]), "name"),
			(changes["tasks"][0], "note"),
			(changes["sprints"][0], "name"),
			(self.ok("GET", f"flow/tasks/{task['id']}/activity")["entries"][0], "text"),
			(self.ok("GET", "basket/lists")["lists"][0], "name"),
			(self.ok("GET", f"basket/lists/{basket['id']}")["items"][0], "note"),
			(self.ok("GET", f"agenda/events/{event['id']}"), "title"),
			(self.ok("GET", "tempo/items")["items"][0], "notes"),
		):
			self.assertEqual(row["i18n"][field]["text"]["fr"], "Dit en français", (row, field))

	def test_a_clash_is_named_in_both_wordings(self):
		event = {"id": uid(), "title": "طبيب", "time_zone": "UTC", "start_local": "2030-01-02T10:00"}
		self.ok("POST", "agenda/events", event)
		self.finish(texts={"en": "Doctor", "fr": "Médecin"})
		when = {"start_local": "2030-01-02T10:15", "end_local": "2030-01-02T10:45", "time_zone": "UTC"}
		clash = self.ok("GET", "agenda/conflicts", query=when)["conflicts"][0]
		self.assertEqual((clash["title"], clash["i18n"]["title"]["text"]["en"]), ("طبيب", "Doctor"))

	def test_closed_list(self):
		self.assertEqual(set(translation.ALLOWED), set(ON), "Lens and Drive are never translated")
		self.assertEqual({app for app, _kind in translation.sources()}, set(ON))
		source = next(iter(translation.sources().values()))
		wrong = translation.Source(
			"drive", "node", "x", {"name": "name"}, "1", source.announce, source.access
		)
		hook = "cloudy_flow.tests.test_translation.WRONG"
		globals()["WRONG"] = (wrong,)
		with self.patch_hooks({"cloudy_translation_sources": [hook]}), self.assertRaises(ValueError):
			translation.sources()

	def test_search_finds_every_language_once(self):
		task = self.task()
		self.finish()
		for words in ("disque dur", "HARD drive", "قرص"):
			found = self.ok("POST", "flow/tasks/search", {"state": "open", "text": words})["tasks"]
			self.assertEqual([t["id"] for t in found], [task["id"]], words)
		found = self.ok("POST", "flow/tasks/search", {"state": "open", "text": "disque"}, user=self.outsider)
		self.assertEqual(found["tasks"], [])
		# Never by the translation of an earlier text, nor while translation is off.
		translation.save_settings({"enabled": False})
		self.assertEqual(
			self.ok("POST", "flow/tasks/search", {"state": "open", "text": "disque"})["tasks"], []
		)
		self.ok("PATCH", f"flow/tasks/{task['id']}", {"title": "Other words"})
		self.assertEqual(frappe.db.sql(f"select count(*) from `{TABLE}`")[0][0], 0, "nothing of it is kept")

	# --- old content, load and switching off

	def test_older_texts_come_after_and_only_when_it_is_quiet(self):
		translation.save_settings({"enabled": False})
		old = self.task("قديم جدا")
		self.assertNotIn("i18n", old)
		translation.save_settings({"enabled": True})
		translation.sweep()
		self.task("جديد جدا")
		jobs.busy = lambda *_: "transfers"
		self.assertEqual(self.claim()["jobs"][0]["text"], "جديد جدا")
		waiting = self.claim()
		self.assertEqual((waiting["jobs"], waiting["waiting"]), ([], "transfers"))
		jobs.busy = lambda *_: None
		self.assertEqual(self.claim()["jobs"][0]["text"], "قديم جدا")

	def test_paused_off_and_without_memory(self):
		task = self.task()
		self.assertEqual(self.claim(ready=False)["waiting"], "memory")
		translation.save_settings({"paused": True})
		self.assertEqual(self.claim()["waiting"], "paused")
		translation.save_settings({"paused": False})
		self.finish()
		translation.save_settings({"enabled": False})
		self.assertEqual(self.claim()["waiting"], "off")
		self.assertNotIn("i18n", self.shown(task["id"]), "off: exactly as before translation")
		self.assertFalse(self.ok("GET", "session")["translate"])
		translation.save_settings({"enabled": True})
		self.assertEqual(self.shown(task["id"])["i18n"]["title"]["text"], SAID, "nothing was lost")

	def test_a_daily_limit_counts_rewritten_texts_too(self):
		given = jobs._given_today()
		self.addCleanup(translation.save_settings, {"daily": 0})
		translation.save_settings({"daily": given + 2})
		task = self.task()
		self.finish()
		self.ok("PATCH", f"flow/tasks/{task['id']}", {"title": "شراء خبز"})
		self.assertEqual(len(self.claim()["jobs"]), 1)
		self.task("Water the plants")
		answer = self.claim()
		self.assertEqual((answer["jobs"], answer["waiting"]), ([], "limit"))
		translation.save_settings({"daily": 0})
		self.assertEqual(len(self.claim()["jobs"]), 1, "nothing was lost, it waited")

	def test_nothing_to_translate(self):
		for title in ("2045", "https://example.org/a-page", "👍", "A4"):
			self.assertNotIn("i18n", self.task(title), title)
		self.assertEqual(self.claim()["jobs"], [])

	def test_deleted_records_take_their_translations_along(self):
		self.task()
		self.finish()
		status, _ = call("GET", "admin/translation", as_user=self.owner)
		self.assertEqual(status, 403, "administrators only")
		frappe.db.sql("delete from flow_task where owner_user = %s", self.owner)
		translation.prune()
		self.assertEqual(frappe.db.sql(f"select count(*) from `{TABLE}`")[0][0], 0)
