import time

import frappe
import pyotp
from frappe.tests import IntegrationTestCase

from cloudy_core.identity import twofactor
from cloudy_core.tests.utils import cleanup, make_user


class TestTwoFactor(IntegrationTestCase):
	@classmethod
	def tearDownClass(cls):
		cleanup()
		super().tearDownClass()

	def enroll(self, user) -> pyotp.TOTP:
		setup = twofactor.begin_enrollment(user, "Cloudy Test")
		self.assertTrue(setup["otpauth_uri"].startswith("otpauth://totp/"))
		totp = pyotp.TOTP(setup["secret"])
		self.assertFalse(twofactor.confirm_enrollment(user, "000000" if totp.now() != "000000" else "111111"))
		self.assertTrue(twofactor.confirm_enrollment(user, totp.now()))
		return totp

	def test_enrollment_stores_the_secret_encrypted_in_frappe(self):
		user = make_user()
		self.assertFalse(twofactor.is_enabled(user))
		totp = self.enroll(user)
		self.assertTrue(twofactor.is_enabled(user))
		stored = frappe.db.get_default(user + "_otpsecret", parent="__2fa")
		self.assertTrue(stored)
		self.assertNotIn(totp.secret, stored)

	def test_codes_are_single_use_and_formatted(self):
		user = make_user()
		totp = self.enroll(user)
		code = totp.at(time.time() + 30)
		self.assertTrue(twofactor.verify(user, code))
		self.assertFalse(twofactor.verify(user, code))
		for bad in ("", "12345", "1234567", "abcdef", None, 123456):
			self.assertFalse(twofactor.verify(user, bad))

	def test_reenrollment_with_a_new_secret_is_not_blocked_by_old_markers(self):
		user = make_user()
		self.enroll(user)
		twofactor.disable(user)
		self.assertFalse(twofactor.is_enabled(user))
		self.enroll(user)

	def test_challenge_attempts_are_bounded(self):
		user = make_user()
		raw = twofactor.create_challenge(user, {"key": user})
		data = twofactor.read_challenge(raw)
		self.assertEqual(data["user"], user)
		for remaining in range(twofactor.CHALLENGE_ATTEMPTS - 1, -1, -1):
			self.assertEqual(twofactor.record_failed_attempt(raw, data), remaining)
		self.assertIsNone(twofactor.read_challenge(raw))
		self.assertIsNone(twofactor.read_challenge("not-a-token"))

	def test_challenge_is_consumed_once(self):
		raw = twofactor.create_challenge(make_user(), {})
		self.assertTrue(twofactor.consume_challenge(raw))
		self.assertFalse(twofactor.consume_challenge(raw))
