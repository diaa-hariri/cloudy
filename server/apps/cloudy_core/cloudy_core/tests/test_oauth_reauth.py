"""Fresh sign-in proof for apps (OAuth max_age) and account deletion from an app without a password
(synthetic accounts only)."""

import base64
import hashlib
import secrets
import time
from datetime import timedelta

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import now_datetime

from cloudy_core import account_deletion
from cloudy_core.identity import oauth
from cloudy_core.tests.utils import DOMAIN, call, cleanup, make_user

REDIRECT = "cloudy://oauth/callback"


def _pkce():
	verifier = secrets.token_urlsafe(48)
	challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
	return verifier, challenge


class TestReauthentication(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		oauth.ensure_default_client()
		frappe.db.commit()

	@classmethod
	def tearDownClass(cls):
		frappe.db.delete("Cloudy App Token", {"user": ["like", f"%@{DOMAIN}"]})
		cleanup()
		super().tearDownClass()

	def tearDown(self):
		for name in ("cloudy_app_token", "cloudy_app_token_hash"):
			setattr(frappe.local, name, None)

	def _tokens(self, user, signed_in_ago=None, max_age=None):
		verifier, challenge = _pkce()
		signed_in = (
			(now_datetime() - timedelta(seconds=signed_in_ago)).isoformat()
			if signed_in_ago is not None
			else None
		)
		url = oauth.authorize(
			user,
			"cloudy-apple",
			REDIRECT,
			challenge,
			"S256",
			None,
			"Test iPhone",
			max_age=max_age,
			authenticated_at=signed_in,
		)
		code = url.split("code=")[1].split("&")[0]
		tokens = oauth.exchange_code("cloudy-apple", code, REDIRECT, verifier)
		frappe.db.commit()
		return tokens

	def _as_app(self, tokens):
		row = oauth._lookup(tokens["access_token"], "access")
		frappe.local.cloudy_app_token = row
		frappe.local.cloudy_app_token_hash = oauth._hash(tokens["access_token"])

	def test_max_age_needs_a_recent_web_sign_in(self):
		user = make_user("reauth")
		frappe.db.commit()
		with self.assertRaises(oauth.OAuthError) as stale:
			self._tokens(user, signed_in_ago=900, max_age=300)
		self.assertEqual(stale.exception.code, "login_required")
		with self.assertRaises(oauth.OAuthError):
			self._tokens(user, signed_in_ago=None, max_age=300)  # no sign-in time known
		with self.assertRaises(oauth.OAuthError) as bad:
			self._tokens(user, signed_in_ago=5, max_age=86400)
		self.assertEqual(bad.exception.code, "invalid_request")
		fresh = self._tokens(user, signed_in_ago=5, max_age=300)
		self.assertIn("auth_time", fresh)
		# OpenID Connect format: an integer number of seconds since the epoch, close to the sign-in 5 s ago.
		self.assertIsInstance(fresh["auth_time"], int)
		self.assertLess(abs(time.time() - 5 - fresh["auth_time"]), 30)
		plain = self._tokens(user)
		self.assertNotIn("auth_time", plain)

	def test_app_deletes_the_account_only_after_a_fresh_sign_in(self):
		user = make_user("leaver-app")
		frappe.db.commit()
		# An ordinary app token (no fresh sign-in) is refused, without a password field to fall back on.
		self._as_app(self._tokens(user))
		status, body = call("POST", "account/deletion", {}, as_user=user)
		self.assertEqual((status, body["code"]), (403, "reauthentication_required"))
		self.assertTrue(frappe.db.get_value("User", user, "enabled"))
		# A token from a fresh sign-in is accepted: the account is disabled and every app token ends.
		fresh = self._tokens(user, signed_in_ago=10, max_age=300)
		self._as_app(fresh)
		status, body = call("POST", "account/deletion", {}, as_user=user)
		self.assertEqual(status, 202, body)
		self.assertFalse(frappe.db.get_value("User", user, "enabled"))
		self.assertIsNotNone(account_deletion.status(user))
		self.assertFalse(oauth._live(oauth._lookup(fresh["access_token"], "access")))
		self.assertEqual(frappe.db.count("Cloudy Device", {"user": user, "status": "active"}), 0)

	def test_proof_expires(self):
		user = make_user("late")
		frappe.db.commit()
		fresh = self._tokens(user, signed_in_ago=10, max_age=300)
		frappe.cache.set_value(
			f"cloudy:oauth:reauth:{oauth._hash(fresh['access_token'])}",
			(now_datetime() - timedelta(seconds=oauth.REAUTH_SECONDS + 5)).isoformat(),
		)
		self._as_app(fresh)
		status, body = call("POST", "account/deletion", {}, as_user=user)
		self.assertEqual((status, body["code"]), (403, "reauthentication_required"))

	def test_browser_request_without_password_is_refused(self):
		user = make_user("browser")
		frappe.db.commit()
		status, body = call("POST", "account/deletion", {}, as_user=user)
		self.assertEqual((status, body["code"]), (400, "password_required"))
