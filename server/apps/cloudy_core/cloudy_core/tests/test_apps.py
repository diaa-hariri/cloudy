"""Settings > Applications (D-189): the site-wide switch per app, enforced by the router for every client."""

import frappe
from frappe.tests import IntegrationTestCase

from cloudy_core import apps, audit
from cloudy_core.tests.utils import call, cleanup, make_user


class AppStateCase(IntegrationTestCase):
	"""Site-wide switches saved and restored around each test."""

	def setUp(self):
		apps.ensure_table()
		self.saved = frappe.db.sql(f"select app, enabled from `{apps.STATE}`")
		frappe.db.sql(f"delete from `{apps.STATE}`")
		frappe.cache.delete_value(apps.CACHE_KEY)
		self.admin = make_user("appsadmin", admin=True)
		self.member = make_user("appsmember")

	def tearDown(self):
		frappe.db.rollback()
		frappe.db.sql(f"delete from `{apps.STATE}`")
		for app, on in self.saved:
			frappe.db.sql(f"insert into `{apps.STATE}` (app, enabled) values (%s, %s)", (app, on))
		frappe.db.commit()
		frappe.cache.delete_value(apps.CACHE_KEY)
		cleanup()


class TestApps(AppStateCase):
	def test_lens_and_drive_stay_on_by_default(self):
		self.assertEqual({a: apps.states()[a] for a in ("lens", "drive")}, {"lens": True, "drive": True})
		self.assertEqual(apps.access_for(self.member)["lens"], True)

	def test_off_refuses_every_route_of_the_app_and_keeps_roles(self):
		status, _ = call("GET", "drive/status", as_user=self.member)
		self.assertEqual(status, 200)
		apps.set_enabled(self.admin, "drive", False)
		status, body = call("GET", "drive/status", as_user=self.member)
		self.assertEqual((status, body["code"], body.get("app")), (403, "app_disabled", "drive"))
		status, body = call("GET", "drive/status", as_user=self.admin)
		self.assertEqual((status, body["code"]), (403, "app_disabled"), "administrators too: the app is off")
		session = call("GET", "session", as_user=self.member)[1]
		self.assertEqual((session["apps"]["drive"], session["app_states"]["drive"]), (False, False))
		self.assertIn("Drive User", frappe.get_roles(self.member), "turning an app off never removes access")
		apps.set_enabled(self.admin, "drive", True)
		self.assertEqual(call("GET", "drive/status", as_user=self.member)[0], 200, "on again: access is back")

	def test_only_administrators_change_it_and_each_change_is_audited_once(self):
		status, body = call("PUT", "admin/apps/lens", {"enabled": False}, as_user=self.member)
		self.assertEqual(status, 403)
		self.assertTrue(apps.enabled("lens"))
		admin = make_user("appskeeper", admin=True)
		audit.flush()
		before = frappe.db.count("Cloudy Audit Event", {"event": "app.disabled", "subject": "lens"})
		status, body = call("PUT", "admin/apps/lens", {"enabled": False}, as_user=admin)
		self.assertEqual((status, body["enabled"], body["changed_by"]), (200, False, admin))
		call("PUT", "admin/apps/lens", {"enabled": False}, as_user=admin)
		audit.flush()
		self.assertEqual(
			frappe.db.count("Cloudy Audit Event", {"event": "app.disabled", "subject": "lens"}), before + 1
		)
		self.assertEqual(call("PUT", "admin/apps/nope", {"enabled": True}, as_user=admin)[0], 404)
		listed = call("GET", "apps", as_user=self.member)[1]
		lens = next(a for a in listed["apps"] if a["id"] == "lens")
		self.assertEqual((lens["on"], lens["enabled"]), (False, False))
		self.assertIsInstance(listed["admins"], list)

	def test_off_stops_notifications_and_scheduled_work_of_the_app(self):
		from cloudy_core.notifications import notify

		apps.set_enabled(self.admin, "lens", False)
		self.assertIsNone(notify(self.member, "lens.upload.completed", {"count": 2}))
		ran = []
		apps.when_enabled("lens")(lambda: ran.append(1))()
		self.assertEqual(ran, [])
		apps.set_enabled(self.admin, "lens", True)
		apps.when_enabled("lens")(lambda: ran.append(1))()
		self.assertEqual(ran, [1])
		self.assertTrue(notify(self.member, "lens.upload.completed", {"count": 2}))

	def test_discovery_tells_clients_which_apps_are_on(self):
		apps.set_enabled(self.admin, "lens", False)
		frappe.set_user("Guest")
		body = call("GET", "discovery")[1]
		frappe.set_user("Administrator")
		self.assertEqual({a["id"]: a["enabled"] for a in body["apps"]}["lens"], False)
		self.assertIn("apps_v1", body["capabilities"]["features"])


class TestAppAccessFromUsers(AppStateCase):
	"""Administration > Users (D-190): every installed app is granted and revoked per account; the server decides."""

	def _account(self, user):
		return frappe.db.get_value("Cloudy Account", {"user": user}, "name")

	def test_grant_and_revoke_each_app_keeping_lens_and_drive(self):
		for a in ("basket", "agenda", "tempo", "flow"):
			apps.set_enabled(self.admin, a, True)
		before = call("GET", "session", as_user=self.member)[1]["apps"]
		self.assertEqual(
			before,
			{"lens": True, "drive": True, "basket": False, "agenda": False, "tempo": False, "flow": False},
		)
		account = self._account(self.member)
		status, body = call(
			"PATCH", f"admin/users/{account}", {"apps": {"basket": True, "tempo": True}}, as_user=self.admin
		)
		self.assertEqual(status, 200, body)
		self.assertEqual(
			body["apps"],
			{"lens": True, "drive": True, "basket": True, "agenda": False, "tempo": True, "flow": False},
		)
		session = call("GET", "session", as_user=self.member)[1]
		self.assertEqual((session["apps"]["basket"], session["apps"]["tempo"]), (True, True))
		self.assertEqual(call("GET", "basket/lists", as_user=self.member)[0], 200, "granted: the app opens")
		day = {"from": "2026-12-01T00:00:00+01:00", "to": "2026-12-02T00:00:00+01:00"}
		self.assertEqual(
			call("GET", "agenda/events", query=day, as_user=self.member)[0], 403, "not granted: refused"
		)

		status, body = call(
			"PATCH", f"admin/users/{account}", {"apps": {"basket": False}}, as_user=self.admin
		)
		self.assertEqual(
			(status, body["apps"]),
			(
				200,
				{"lens": True, "drive": True, "basket": False, "agenda": False, "tempo": True, "flow": False},
			),
		)
		self.assertEqual(call("GET", "basket/lists", as_user=self.member)[0], 403, "revoked: refused at once")

		apps.set_enabled(self.admin, "tempo", False)
		session = call("GET", "session", as_user=self.member)[1]
		self.assertFalse(session["apps"]["tempo"], "a granted app that is off for the server stays closed")
		self.assertIn("Tempo User", frappe.get_roles(self.member), "and the grant is kept")

	def test_only_administrators_grant_and_new_accounts_get_only_what_is_asked(self):
		apps.set_enabled(self.admin, "basket", True)
		status, _ = call(
			"PATCH",
			f"admin/users/{self._account(self.member)}",
			{"apps": {"basket": True}},
			as_user=self.member,
		)
		self.assertEqual(status, 403)
		self.assertNotIn("Basket User", frappe.get_roles(self.member))

		from cloudy_core.tests.utils import address

		plain, chosen = address("appsnewplain"), address("appsnewbasket")
		self.assertEqual(
			call("POST", "admin/users", {"email": plain, "full_name": "Plain"}, as_user=self.admin)[0], 201
		)
		status, body = call(
			"POST",
			"admin/users",
			{"email": chosen, "full_name": "Chosen", "apps": {"basket": True}},
			as_user=self.admin,
		)
		self.assertEqual(status, 201, body)
		self.assertNotIn("Basket User", frappe.get_roles(plain), "never granted by default")
		self.assertIn("Basket User", frappe.get_roles(chosen))
