"""The administrators' 2FA policy (identity/admin_policy.py) in both states: enforcement on the admin API and in
the guard, changes protected by reauthentication and the authenticator code, audit, and the operator recovery
commands. Synthetic accounts only; the site's policy is put back as it was."""

import time

import frappe
import pyotp
from frappe.tests import IntegrationTestCase
from werkzeug.test import EnvironBuilder
from werkzeug.wrappers import Request

from cloudy_core import audit, guard
from cloudy_core.identity import admin_policy, sessions, twofactor
from cloudy_core.tests.utils import PASSWORD, call, cleanup, make_user


class TestAdminTwoFactorPolicy(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.original = admin_policy.required()

	@classmethod
	def tearDownClass(cls):
		frappe.set_user("Administrator")
		admin_policy.set_required(cls.original, via="operator")
		audit.flush()
		frappe.db.commit()
		cleanup()
		super().tearDownClass()

	def setUp(self):
		frappe.set_user("Administrator")

	def policy(self, required: bool):
		admin_policy.set_required(required, via="operator")
		audit.flush()
		frappe.db.commit()

	def enrolled_admin(self) -> tuple[str, pyotp.TOTP]:
		user = make_user("policy-admin", admin=True, two_factor=False)
		setup = twofactor.begin_enrollment(user, "Cloudy Test")
		totp = pyotp.TOTP(setup["secret"])
		self.assertTrue(twofactor.confirm_enrollment(user, totp.now()))
		frappe.db.commit()
		return user, totp

	def last_event(self, actor: str) -> dict:
		audit.flush()
		row = frappe.get_all(
			"Cloudy Audit Event",
			filters={"event": admin_policy.EVENT, "actor": actor},
			fields=["outcome", "details"],
			order_by="creation desc",
			limit=1,
		)
		self.assertTrue(row, "no audit event")
		return {"outcome": row[0].outcome, **frappe.parse_json(row[0].details or "{}")}

	# --- enforcement in both states -----------------------------------------------------------------

	def test_required_withholds_administration_from_admins_without_2fa(self):
		self.policy(True)
		admin = make_user("policy-no2fa", admin=True, two_factor=False)
		status, body = call("GET", "admin/settings", as_user=admin)
		self.assertEqual((status, body["code"]), (403, "two_factor_required"))
		enrolled = make_user("policy-2fa", admin=True)
		self.assertEqual(call("GET", "admin/settings", as_user=enrolled)[0], 200)

	def test_optional_lets_admins_without_2fa_in_and_keeps_every_other_check(self):
		self.policy(False)
		admin = make_user("policy-no2fa", admin=True, two_factor=False)
		status, body = call("GET", "admin/settings", as_user=admin)
		self.assertEqual(status, 200)
		self.assertFalse(body["admin_two_factor_required"])
		self.assertEqual(call("GET", "admin/users", as_user=admin)[0], 200)
		# Not an administrator: still refused, whatever the policy.
		ordinary = make_user("policy-user")
		self.assertEqual(call("GET", "admin/settings", as_user=ordinary)[0], 403)
		frappe.set_user("Guest")
		self.assertEqual(call("GET", "admin/settings")[0], 401)

	def test_guard_follows_the_policy_for_desk(self):
		frappe.local.request = Request(EnvironBuilder(path="/desk").get_environ())
		frappe.set_user("Administrator")
		frappe.local.session.data = frappe._dict()
		original_check = sessions.problem_with_current
		original_flag = twofactor.is_enabled("Administrator")
		sessions.problem_with_current = lambda user: None
		try:
			twofactor._set_flag("Administrator", False)
			self.policy(True)
			with self.assertRaises(guard.Stop) as stop:
				guard.before_request()
			self.assertEqual(stop.exception.response.headers["Location"], "/account/security")
			self.policy(False)
			guard.before_request()  # allowed through
		finally:
			sessions.problem_with_current = original_check
			twofactor._set_flag("Administrator", original_flag)
			frappe.local.request = None

	def test_the_policy_never_touches_anyones_own_2fa(self):
		user, _ = self.enrolled_admin()
		member = make_user("policy-member", two_factor=True)
		self.policy(False)
		self.assertTrue(twofactor.is_enabled(user))
		self.assertTrue(twofactor.is_enabled(member))
		self.assertEqual(call("GET", "account/two-factor", as_user=member)[1]["enabled"], True)

	# --- changing the policy ------------------------------------------------------------------------

	def test_the_generic_settings_route_cannot_change_it(self):
		admin = make_user("policy-admin", admin=True)
		status, body = call("PATCH", "admin/settings", {"admin_two_factor_required": False}, as_user=admin)
		self.assertEqual((status, body["code"]), (400, "validation_error"))

	def test_relaxing_needs_the_password_and_the_authenticator_code(self):
		self.policy(True)
		admin, totp = self.enrolled_admin()
		status, body = call(
			"PUT",
			"admin/settings/admin-two-factor",
			{"required": False, "password": "wrong-password"},
			as_user=admin,
		)
		self.assertEqual((status, body["code"]), (403, "wrong_password"))
		self.assertEqual(self.last_event(admin)["reason"], "wrong_password")
		status, body = call(
			"PUT", "admin/settings/admin-two-factor", {"required": False, "password": PASSWORD}, as_user=admin
		)
		self.assertEqual((status, body["code"]), (403, "invalid_code"))
		self.assertEqual(
			self.last_event(admin),
			{"outcome": "denied", "required": False, "via": "settings", "reason": "invalid_code"},
		)
		self.assertTrue(admin_policy.required())
		code = totp.at(time.time() + 30)
		status, body = call(
			"PUT",
			"admin/settings/admin-two-factor",
			{"required": False, "password": PASSWORD, "code": code},
			as_user=admin,
		)
		self.assertEqual(status, 200)
		self.assertFalse(body["admin_two_factor_required"])
		self.assertFalse(admin_policy.required())
		self.assertEqual(
			self.last_event(admin),
			{"outcome": "success", "required": False, "previous": True, "via": "settings"},
		)
		# A code is accepted once.
		status, _ = call(
			"PUT",
			"admin/settings/admin-two-factor",
			{"required": True, "password": PASSWORD, "code": code},
			as_user=admin,
		)
		self.assertEqual(status, 403)
		status, body = call(
			"PUT",
			"admin/settings/admin-two-factor",
			{"required": True, "password": PASSWORD, "code": totp.at(time.time() - 30)},
			as_user=admin,
		)
		self.assertEqual(status, 200)
		self.assertTrue(body["admin_two_factor_required"])

	def test_an_admin_without_2fa_cannot_require_it_and_lock_themselves_out(self):
		self.policy(False)
		admin = make_user("policy-no2fa", admin=True, two_factor=False)
		frappe.db.commit()  # a refused request rolls back what is not committed
		status, body = call(
			"PUT", "admin/settings/admin-two-factor", {"required": True, "password": PASSWORD}, as_user=admin
		)
		self.assertEqual((status, body["code"]), (409, "two_factor_not_enabled"))
		self.assertFalse(admin_policy.required())
		self.assertEqual(self.last_event(admin)["reason"], "actor_without_two_factor")
		# Without 2FA the password alone confirms the other direction (nothing to relax beyond it).
		self.policy(False)
		status, _ = call(
			"PUT", "admin/settings/admin-two-factor", {"required": False, "password": PASSWORD}, as_user=admin
		)
		self.assertEqual(status, 200)

	def test_only_administrators_change_it(self):
		member = make_user("policy-member")
		status, _ = call(
			"PUT",
			"admin/settings/admin-two-factor",
			{"required": False, "password": PASSWORD},
			as_user=member,
		)
		self.assertEqual(status, 403)

	# --- operator recovery --------------------------------------------------------------------------

	def test_operator_recovery(self):
		self.policy(True)
		self.assertTrue(admin_policy.set_required(False, via="operator"))
		self.assertFalse(
			admin_policy.set_required(False, via="operator"), "unchanged: nothing recorded twice"
		)
		self.assertEqual(self.last_event("Administrator")["via"], "operator")
		admin, _ = self.enrolled_admin()
		self.assertTrue(admin_policy.reset_account_two_factor(admin, via="operator"))
		self.assertFalse(twofactor.is_enabled(admin))
		self.assertFalse(admin_policy.reset_account_two_factor(admin, via="operator"))
		audit.flush()
		self.assertTrue(
			frappe.db.exists(
				"Cloudy Audit Event", {"event": "two_factor.reset_by_operator", "subject": admin}
			)
		)
