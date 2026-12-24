"""Request guard: path policy, session validation and refusal of Frappe's own sign-in paths."""

from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase
from werkzeug.test import EnvironBuilder
from werkzeug.wrappers import Request, Response

from cloudy_core import guard
from cloudy_core.identity import sessions, twofactor
from cloudy_core.tests.utils import cleanup, make_user


class GuardCase(IntegrationTestCase):
	def setUp(self):
		self._request = getattr(frappe.local, "request", None)

	def tearDown(self):
		frappe.local.request = self._request
		frappe.set_user("Administrator")

	def outcome(self, path, user="Guest", headers=None, form=None):
		frappe.local.request = Request(EnvironBuilder(path=path, headers=headers or {}).get_environ())
		frappe.set_user(user)  # also empties form_dict
		frappe.local.session.data = frappe._dict()
		frappe.local.form_dict = frappe._dict(form or {})
		try:
			guard.before_request()
		except guard.Stop as stop:
			response = stop.response
			return response.status_code, response.headers.get("Location", "")
		return "allowed", ""


class TestPathPolicy(GuardCase):
	@classmethod
	def tearDownClass(cls):
		cleanup()
		super().tearDownClass()

	def test_guest(self):
		self.assertEqual(self.outcome(guard.DISPATCH), ("allowed", ""))
		self.assertEqual(self.outcome("/desk"), (302, "/admin/emergency?next=/desk"))
		self.assertEqual(self.outcome("/app/user/x"), (302, "/admin/emergency?next=/app/user/x"))
		self.assertEqual(self.outcome("/login"), (302, "/signin"))
		self.assertEqual(self.outcome("/update-password"), (302, "/recover"))
		for path in ("/api/method/frappe.auth.get_logged_user", "/api/resource/User", "/api/v2/method/ping"):
			self.assertEqual(self.outcome(path)[0], 404, path)
		for path in ("/contact", "/private/files/a.txt", "/apps", "/desktop"):
			self.assertEqual(self.outcome(path)[0], 404, path)

	def test_cmd_never_replaces_the_requested_path(self):
		user = make_user()
		with patch.object(guard.sessions, "problem_with_current", return_value=None):
			for path in (guard.DISPATCH, guard.SOCKET_USER_INFO, "/", "/desk", "/api/method/ping"):
				for who in ("Guest", user):
					self.assertEqual(self.outcome(path, who, form={"cmd": "ping"})[0], 404, (path, who))
			self.assertEqual(self.outcome(guard.DISPATCH, "Administrator", form={"cmd": "ping"})[0], 404)
			self.assertEqual(self.outcome(guard.DISPATCH, user, form={"cmd": ""}), ("allowed", ""))

	def test_redirect_targets_are_edge_pages(self):
		# Never a path the guard itself handles, so no redirect can loop.
		for target in (guard.EMERGENCY_SIGN_IN, "/", *guard.WEBSITE_REDIRECTS.values()):
			self.assertFalse(target.startswith("/api/") or guard._is_desk(target), target)

	def test_authorization_header_is_refused_everywhere(self):
		for path in (guard.DISPATCH, "/api/method/ping", "/desk"):
			self.assertEqual(self.outcome(path, headers={"Authorization": "token a:b"})[0], 401)

	def test_system_manager_is_allowed_through(self):
		frappe.local.request = Request(EnvironBuilder(path="/desk").get_environ())
		frappe.set_user("Administrator")
		frappe.local.session.data = frappe._dict()
		original = sessions.problem_with_current
		sessions.problem_with_current = lambda user: None
		try:
			# Without 2FA (required for administrators) Desk redirects to the security page.
			twofactor._set_flag("Administrator", False)
			with self.assertRaises(guard.Stop) as stop:
				guard.before_request()
			self.assertEqual(stop.exception.response.headers["Location"], "/account/security")
			twofactor._set_flag("Administrator", True)
			guard.before_request()
			frappe.local.request = Request(EnvironBuilder(path="/api/resource/User").get_environ())
			guard.before_request()
		finally:
			sessions.problem_with_current = original
			twofactor._set_flag("Administrator", False)


class TestSessionValidity(GuardCase):
	@classmethod
	def tearDownClass(cls):
		cleanup()
		super().tearDownClass()

	def device(self, user, status="active"):
		return frappe.get_doc(
			{"doctype": "Cloudy Device", "user": user, "status": status, "label": "t"}
		).insert(ignore_permissions=True)

	def check(self, user, **data):
		frappe.set_user(user)
		frappe.local.session.data = frappe._dict(data)
		return sessions.problem_with_current(user)

	def test_reasons(self):
		from cloudy_core.identity import accounts

		user = make_user()
		epoch = accounts.get_account(user).session_epoch
		device = self.device(user)
		self.assertIsNone(self.check(user, cloudy_device=device.name, cloudy_epoch=epoch))
		self.assertEqual(self.check(user, cloudy_epoch=epoch), "unbound_session")
		self.assertEqual(
			self.check(user, cloudy_device=device.name, cloudy_epoch=epoch + 1), "session_invalidated"
		)
		self.assertEqual(
			self.check(
				user, cloudy_device=device.name, cloudy_epoch=epoch, session_end="2000-01-01T00:00:00+00:00"
			),
			"session_expired",
		)
		other = self.device(make_user("other"))
		self.assertEqual(self.check(user, cloudy_device=other.name, cloudy_epoch=epoch), "device_revoked")
		revoked = self.device(user, "revoked")
		self.assertEqual(self.check(user, cloudy_device=revoked.name, cloudy_epoch=epoch), "device_revoked")
		frappe.db.set_value("User", user, "enabled", 0)
		self.assertEqual(self.check(user, cloudy_device=device.name, cloudy_epoch=epoch), "account_disabled")


class TestNativeSignInRefusal(IntegrationTestCase):
	def test_before_login_always_refuses(self):
		with self.assertRaises(frappe.AuthenticationError):
			guard.refuse_native_login()
		self.assertTrue(frappe.db.exists("Cloudy Audit Event", {"event": "auth.native_login_refused"}))

	def test_session_creation_needs_cloudy_sign_in(self):
		frappe.set_user("Guest")
		guard.on_session_creation()  # guest sessions are fine
		frappe.set_user("Administrator")
		frappe.local.session.sid = "not-a-real-session"
		frappe.flags.cloudy_session_creation = True
		try:
			guard.on_session_creation()
		finally:
			frappe.flags.cloudy_session_creation = False
		with self.assertRaises(frappe.AuthenticationError):
			guard.on_session_creation()

	def test_frappe_errors_on_the_api_become_problem_json(self):
		frappe.set_user("Guest")
		request = Request(EnvironBuilder(path=guard.DISPATCH, method="POST").get_environ())
		frappe.local.response = frappe._dict(exc_type="CSRFTokenError")
		response = Response('{"exc": "Traceback ..."}', status=400, mimetype="application/json")
		guard.after_request(response, request)
		self.assertEqual(response.status_code, 403)
		self.assertEqual(response.mimetype, "application/problem+json")
		self.assertIn("csrf_token_invalid", response.get_data(as_text=True))
		self.assertNotIn("Traceback", response.get_data(as_text=True))
		frappe.set_user("Administrator")
