"""Tokens, passwords, accounts and roles at service level."""

from datetime import timedelta

import frappe
from frappe.tests import IntegrationTestCase

from cloudy_core import apps
from cloudy_core.api.router import ApiError
from cloudy_core.identity import accounts, passwords, tokens
from cloudy_core.tests.utils import PASSWORD, address, cleanup, make_user


class TestTokens(IntegrationTestCase):
	@classmethod
	def tearDownClass(cls):
		cleanup()
		super().tearDownClass()

	def test_only_the_hash_is_stored(self):
		user = make_user()
		raw = tokens.issue("password_reset", timedelta(minutes=5), user=user)
		self.assertTrue(tokens.well_formed(raw))
		self.assertFalse(frappe.db.exists("Cloudy Token", {"token_hash": raw}))
		self.assertTrue(frappe.db.exists("Cloudy Token", {"token_hash": tokens.hash_token(raw)}))

	def test_lifecycle_and_uniform_failures(self):
		user = make_user()
		first = tokens.issue("password_reset", timedelta(minutes=5), user=user)
		second = tokens.issue("password_reset", timedelta(minutes=5), user=user)
		doc = tokens.lookup("password_reset", second, lock=True)
		tokens.mark_used(doc)
		expired = tokens.issue("account_activation", timedelta(seconds=-1), user=user)
		for raw, purpose in (
			(first, "password_reset"),  # superseded
			(second, "password_reset"),  # used
			(expired, "account_activation"),  # expired
			(tokens.new_token(), "password_reset"),  # unknown
			("short", "password_reset"),  # malformed
			(second, "account_activation"),  # wrong purpose
		):
			with self.subTest(purpose=purpose), self.assertRaises(ApiError) as ctx:
				tokens.lookup(purpose, raw)
			self.assertEqual((ctx.exception.status, ctx.exception.code), (410, "link_invalid"))


class TestPasswords(IntegrationTestCase):
	def test_policy(self):
		passwords.check(PASSWORD)
		for weak, code in (
			("", "weak_password"),
			("short", "weak_password"),
			("password123", "weak_password"),
			("x" * 300, "weak_password"),
		):
			with self.subTest(weak=weak[:20]), self.assertRaises(ApiError) as ctx:
				passwords.check(weak)
			self.assertEqual(ctx.exception.code, code)

	def test_personal_information_lowers_the_score(self):
		with self.assertRaises(ApiError):
			passwords.check("orchardquietperson", ("orchardquietperson@example.com", "Quiet Orchard"))


class TestAccounts(IntegrationTestCase):
	@classmethod
	def tearDownClass(cls):
		cleanup()
		super().tearDownClass()

	def test_provisioned_account_is_a_website_user_with_cloudy_roles(self):
		email = make_user(apps=("lens",))
		self.assertEqual(frappe.db.get_value("User", email, "user_type"), "Website User")
		roles = set(frappe.get_roles(email))
		self.assertIn(accounts.ROLE_USER, roles)
		self.assertIn("Lens User", roles)
		self.assertNotIn("Drive User", roles)
		self.assertNotIn(accounts.ROLE_ADMIN, roles)
		self.assertNotIn("System Manager", roles)
		self.assertEqual(
			accounts.access(email),
			{
				"apps": {**dict.fromkeys(accounts.app_roles(), False), "lens": True},
				"app_states": apps.states(),
				"admin": False,
			},
		)
		self.assertTrue(accounts.can_sign_in(email))
		self.assertEqual(accounts.get_account(email).session_epoch, 1)

	def test_duplicates_are_refused(self):
		email = make_user()
		with self.assertRaises(ApiError) as ctx:
			make_user_with(email)
		self.assertEqual(ctx.exception.code, "account_exists")

	def test_emails_are_normalised(self):
		self.assertEqual(accounts.normalise_email("  Mixed.Case@Example.COM "), "mixed.case@example.com")
		for bad in ("", "no-at", "a@b", "a b@c.example", None, 5):
			with self.subTest(bad=bad), self.assertRaises(ApiError):
				accounts.normalise_email(bad)

	def test_access_changes(self):
		email = make_user(apps=())
		changes = accounts.set_access(email, apps={"lens": True, "drive": False}, admin=True)
		self.assertEqual(sorted(changes["granted"]), ["Cloudy Admin", "Lens User"])
		self.assertEqual(
			accounts.access(email),
			{
				"apps": {**dict.fromkeys(accounts.app_roles(), False), "lens": True},
				"app_states": apps.states(),
				"admin": True,
			},
		)
		self.assertEqual(accounts.set_access(email, apps={"lens": True}), {"granted": [], "removed": []})
		self.assertEqual(frappe.db.get_value("User", email, "user_type"), "Website User")

	def test_deactivation_bumps_the_session_epoch(self):
		email = make_user()
		before = accounts.get_account(email).session_epoch
		self.assertTrue(accounts.set_enabled(email, False))
		self.assertFalse(frappe.db.get_value("User", email, "enabled"))
		self.assertEqual(accounts.get_account(email).session_epoch, before + 1)
		self.assertFalse(accounts.set_enabled(email, False))
		self.assertTrue(accounts.set_enabled(email, True))

	def test_builtin_users_are_protected(self):
		self.assertTrue(accounts.is_protected("Administrator"))
		self.assertTrue(accounts.is_protected("Guest"))
		self.assertFalse(accounts.can_sign_in("Guest"))
		self.assertFalse(accounts.is_protected(make_user()))

	def test_roles_never_grant_desk(self):
		for role in ("Cloudy User", "Cloudy Admin", "Lens User", "Drive User"):
			self.assertEqual(frappe.db.get_value("Role", role, "desk_access"), 0, role)


def make_user_with(email):
	return accounts.provision(
		email, "Dup", password=PASSWORD, apps={}, admin=False, created_via="admin", email_verified=True
	)


class TestCredentials(IntegrationTestCase):
	@classmethod
	def tearDownClass(cls):
		cleanup()
		super().tearDownClass()

	def test_verify(self):
		from cloudy_core.identity import credentials

		email = make_user()
		self.assertEqual(credentials.verify(email.upper(), PASSWORD), email)
		self.assertIsNone(credentials.verify(email, PASSWORD + "x"))
		self.assertIsNone(credentials.verify(address("nobody"), PASSWORD))
		self.assertIsNone(credentials.verify("", PASSWORD))
		self.assertTrue(credentials.verify_user(email, PASSWORD))
		self.assertFalse(credentials.verify_user(email, "nope"))
