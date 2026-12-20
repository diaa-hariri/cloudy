"""Notification centre, activity status and account deletion (synthetic accounts only)."""

from datetime import timedelta
from unittest import mock

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import now_datetime

from cloudy_core import account_deletion, notifications
from cloudy_core.identity import accounts
from cloudy_core.tests.utils import PASSWORD, call, cleanup, make_user

DOCTYPE = notifications.DOCTYPE


class TestNotifications(IntegrationTestCase):
	@classmethod
	def tearDownClass(cls):
		cleanup()
		super().tearDownClass()

	def setUp(self):
		self.user = make_user("notify")
		frappe.db.commit()

	def test_notify_list_and_read_state(self):
		first = notifications.notify(self.user, "security.password.changed", link="/account?tab=security")
		second = notifications.notify(
			self.user, "drive.share.received", {"owner": "Ada", "name": "Plans"}, "/drive/shared"
		)
		frappe.db.commit()
		status, body = call("GET", "notifications/summary", as_user=self.user)
		self.assertEqual((status, body), (200, {"unread": 2}))

		status, body = call("GET", "notifications", as_user=self.user)
		self.assertEqual(status, 200)
		self.assertEqual([i["id"] for i in body["items"]], [second, first])  # newest first
		item = body["items"][0]
		self.assertEqual(item["category"], "sharing")
		self.assertEqual(item["params"], {"owner": "Ada", "name": "Plans"})
		self.assertEqual(item["title"], "Ada shared “Plans”")
		self.assertFalse(item["read"])

		status, body = call("POST", f"notifications/{second}/read", as_user=self.user)
		self.assertEqual((status, body["read"]), (200, True))
		status, body = call("GET", "notifications", query={"unread": "true"}, as_user=self.user)
		self.assertEqual([i["id"] for i in body["items"]], [first])
		status, body = call("POST", f"notifications/{second}/unread", as_user=self.user)
		self.assertFalse(body["read"])

		status, body = call("POST", "notifications/read-all", {}, as_user=self.user)
		self.assertEqual((status, body), (200, {"unread": 0}))
		self.assertEqual(notifications.read_all(self.user), 0)

		status, _ = call("DELETE", f"notifications/{first}", as_user=self.user)
		self.assertEqual(status, 204)
		self.assertFalse(frappe.db.exists(DOCTYPE, first))

	def test_other_users_notifications_are_invisible(self):
		other = make_user("notify-other")
		name = notifications.notify(other, "security.password.changed")
		frappe.db.commit()
		self.assertEqual(call("POST", f"notifications/{name}/read", as_user=self.user)[0], 404)
		self.assertEqual(call("DELETE", f"notifications/{name}", as_user=self.user)[0], 404)
		self.assertEqual(call("GET", "notifications", as_user=self.user)[1]["items"], [])
		self.assertIsNone(frappe.db.get_value(DOCTYPE, name, "read_at"))

	def test_unknown_kinds_links_and_system_users_are_refused(self):
		self.assertIsNone(notifications.notify(self.user, "no.such.kind"))
		self.assertIsNone(notifications.notify("Administrator", "security.password.changed"))
		name = notifications.notify(self.user, "security.password.changed", link="https://example.com/")
		self.assertIsNone(frappe.db.get_value(DOCTYPE, name, "link"))  # only in-app paths

	def test_preferences_and_always_on_security(self):
		status, body = call(
			"PATCH",
			"notifications/preferences",
			{"categories": {"sharing": False, "security": False}},
			as_user=self.user,
		)
		self.assertEqual(status, 200)
		self.assertFalse(body["categories"]["sharing"])
		self.assertTrue(body["categories"]["security"])
		self.assertEqual(body["always_on"], ["security"])
		# Only categories that can receive something are offered (memories and server have no kinds yet).
		self.assertEqual(body["available"], notifications.available_categories(self.user))
		self.assertNotIn("lists", body["available"])  # Basket is not part of this account (D-190)
		self.assertIn("processing", body["available"])
		self.assertNotIn("memories", body["available"])
		self.assertEqual(
			call("GET", "notifications/preferences", as_user=self.user)[1]["available"], body["available"]
		)
		self.assertIsNone(notifications.notify(self.user, "lens.album.shared", {"owner": "A", "album": "B"}))
		self.assertIsNotNone(notifications.notify(self.user, "security.password.changed"))

	def test_grouped_notifications_coalesce_while_unread(self):
		a = notifications.notify(
			self.user, "drive.upload.completed", {"count": 1}, "/drive", group_key="drive.upload.completed"
		)
		b = notifications.notify(
			self.user, "drive.upload.completed", {"count": 2}, "/drive", group_key="drive.upload.completed"
		)
		self.assertEqual(a, b)
		row = frappe.db.get_value(DOCTYPE, a, ["count", "body"], as_dict=True)
		self.assertEqual(row.count, 2)
		self.assertEqual(row.body, "3 files were added to Drive.")
		notifications.set_read(self.user, a, True)
		c = notifications.notify(
			self.user, "drive.upload.completed", {"count": 1}, "/drive", group_key="drive.upload.completed"
		)
		self.assertNotEqual(a, c)  # a read notification is not reopened

	def test_paging_with_cursor(self):
		for _ in range(5):
			notifications.notify(self.user, "security.password.changed")
		page = notifications.list_for(self.user, limit=2)
		seen = [i["id"] for i in page["items"]]
		while page["next"]:
			page = notifications.list_for(self.user, limit=2, before=page["next"])
			seen += [i["id"] for i in page["items"]]
		self.assertEqual(len(seen), 5)
		self.assertEqual(len(set(seen)), 5)

	def test_retention(self):
		old_read = notifications.notify(self.user, "security.password.changed")
		old_unread = notifications.notify(self.user, "security.two_factor.enabled")
		fresh = notifications.notify(self.user, "security.two_factor.disabled")
		past = now_datetime() - timedelta(days=notifications.READ_DAYS + 1)
		frappe.db.set_value(DOCTYPE, old_read, "read_at", past, update_modified=False)
		very_old = now_datetime() - timedelta(days=notifications.KEEP_DAYS + 1)
		frappe.db.set_value(DOCTYPE, old_unread, "modified", very_old, update_modified=False)
		notifications.purge()
		self.assertFalse(frappe.db.exists(DOCTYPE, old_read))
		self.assertFalse(frappe.db.exists(DOCTYPE, old_unread))
		self.assertTrue(frappe.db.exists(DOCTYPE, fresh))

	def test_upload_and_quota_notifications(self):
		from cloudy_core.storage import engine

		account = {"used_bytes": 85, "quota_bytes": 100}
		engine._notify_commit({"user": self.user, "app": "lens", "device": "dev"}, account, 6)
		kinds = frappe.get_all(DOCTYPE, filters={"user": self.user}, pluck="kind")
		self.assertEqual(sorted(kinds), ["lens.upload.completed", "storage.quota.warning"])
		# Already above the threshold, or a server import (no device): nothing new.
		engine._notify_commit(
			{"user": self.user, "app": "lens", "device": None}, {"used_bytes": 91, "quota_bytes": 100}, 2
		)
		self.assertEqual(frappe.db.count(DOCTYPE, {"user": self.user}), 2)

	def test_activity(self):
		status, body = call("GET", "activity", as_user=self.user)
		self.assertEqual(status, 200)
		self.assertIn("server_time", body)
		self.assertIsInstance(body["storage_ready"], bool)
		self.assertIsInstance(body["counters"], dict)
		self.assertTrue(all(isinstance(v, int) for v in body["counters"].values()))
		# Failures are reported apart: they are not work in progress.
		self.assertIsInstance(body["problems"], dict)
		self.assertFalse([k for k in body["counters"] if k.endswith("_failed")])
		if "cloudy_lens" in frappe.get_installed_apps():
			self.assertEqual(body["problems"].get("lens_failed"), 0)


class TestAccountDeletion(IntegrationTestCase):
	@classmethod
	def tearDownClass(cls):
		cleanup()
		super().tearDownClass()

	def test_self_service_deletion_needs_the_password(self):
		user = make_user("leaver")
		frappe.db.commit()  # a refused request rolls back
		status, body = call("POST", "account/deletion", {"password": "Wrong-Password-1234"}, as_user=user)
		self.assertEqual((status, body["code"]), (403, "wrong_password"))
		self.assertTrue(frappe.db.get_value("User", user, "enabled"))

		status, body = call("POST", "account/deletion", {"password": PASSWORD}, as_user=user)
		self.assertEqual(status, 202)
		self.assertFalse(body["requested_by_admin"])
		self.assertFalse(frappe.db.get_value("User", user, "enabled"))
		self.assertIsNotNone(account_deletion.status(user))

	def test_admin_schedules_and_cancels(self):
		admin = make_user("deleter", admin=True)
		user = make_user("target")
		account_id = accounts.get_account(user).name
		status, body = call("POST", f"admin/users/{account_id}/deletion", {}, as_user=admin)
		self.assertEqual(status, 202)
		self.assertTrue(body["requested_by_admin"])
		status, body = call("POST", f"admin/users/{account_id}/deletion", {}, as_user=admin)
		self.assertEqual((status, body["code"]), (409, "deletion_already_scheduled"))
		status, body = call("DELETE", f"admin/users/{account_id}/deletion", as_user=admin)
		self.assertEqual(status, 200)
		self.assertIsNone(body["deletion_due_at"])
		self.assertTrue(frappe.db.get_value("User", user, "enabled"))
		own = accounts.get_account(admin).name
		status, body = call("POST", f"admin/users/{own}/deletion", {}, as_user=admin)
		self.assertEqual((status, body["code"]), (409, "self_lockout"))

	def test_protected_and_last_admin(self):
		with self.assertRaises(Exception):
			account_deletion.schedule("Administrator", "Administrator")
		admin = make_user("sole-admin", admin=True)
		with mock.patch.object(account_deletion, "_other_active_admins", return_value=0):
			with self.assertRaises(Exception) as ctx:
				account_deletion.schedule(admin, admin)
		self.assertEqual(getattr(ctx.exception, "code", None), "last_admin")

	def test_purge_due_never_touches_accounts_without_a_due_date(self):
		# Regression (incident of 2026-12-07): a `<=` filter through get_all matched NULL dates,
		# so the hourly job deleted every account. Bystanders must survive.
		bystander = make_user("bystander")
		cancelled = make_user("cancelled")
		pending = make_user("pending")
		account_deletion.schedule(cancelled, cancelled)
		account_deletion.cancel(cancelled, "Administrator")
		account_deletion.schedule(pending, pending)
		frappe.db.commit()
		self.assertIsNone(frappe.db.get_value("Cloudy Account", {"user": bystander}, "deletion_due_at"))
		account_deletion.purge_due()
		for user in (bystander, cancelled, pending):
			self.assertTrue(frappe.db.exists("User", user), user)
			self.assertTrue(frappe.db.exists("Cloudy Account", {"user": user}), user)
		self.assertTrue(frappe.db.exists("User", "Administrator"))
		self.assertTrue(frappe.db.get_value("User", bystander, "enabled"))

	def test_purge_refuses_an_account_that_is_not_due(self):
		user = make_user("not-due")
		frappe.db.commit()
		with self.assertRaises(RuntimeError):
			account_deletion.purge(user)
		account_deletion.schedule(user, user)
		with self.assertRaises(RuntimeError):  # scheduled, but the grace period is not over
			account_deletion.purge(user)
		frappe.db.set_value(
			"Cloudy Account", {"user": user}, "deletion_due_at", now_datetime() - timedelta(minutes=1)
		)
		frappe.db.set_value("User", user, "enabled", 1)
		with self.assertRaises(RuntimeError):  # re-enabled by hand: never deleted
			account_deletion.purge(user)
		self.assertTrue(frappe.db.exists("User", user))
		frappe.db.rollback()

	def test_purge_due_deletes_the_account_and_its_records(self):
		user = make_user("gone")
		notifications.notify(user, "security.password.changed")
		account_deletion.schedule(user, user)
		frappe.db.commit()
		account_deletion.purge_due()  # not due yet
		self.assertTrue(frappe.db.exists("User", user))
		frappe.db.set_value(
			"Cloudy Account", {"user": user}, "deletion_due_at", now_datetime() - timedelta(minutes=1)
		)
		frappe.db.commit()
		account_deletion.purge_due()
		self.assertFalse(frappe.db.exists("User", user))
		self.assertFalse(frappe.db.exists("Cloudy Account", {"user": user}))
		self.assertFalse(frappe.db.exists(DOCTYPE, {"user": user}))
