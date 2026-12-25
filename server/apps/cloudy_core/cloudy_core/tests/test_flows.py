"""Guest flows (recovery, activation, invitations, registration) through the real router, in-process."""

import json
import re
from datetime import timedelta

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import now_datetime

from cloudy_core import mail, ratelimit
from cloudy_core.identity import accounts, credentials, invitations
from cloudy_core.tests.utils import PASSWORD, address, call, cleanup, make_user

NEW_PASSWORD = "Silver-Meadow-9152-Compass"
LINK = re.compile(r"#token=([A-Za-z0-9_-]{43})")


def last_token(email: str) -> str:
	return LINK.search(mail.captured(email)[0]["body"]).group(1)


class FlowCase(IntegrationTestCase):
	def setUp(self):
		ratelimit.reset_all()
		frappe.set_user("Guest")

	def tearDown(self):
		frappe.set_user("Administrator")
		self.set_policy("invitation")
		frappe.db.commit()

	@classmethod
	def tearDownClass(cls):
		frappe.set_user("Administrator")
		cleanup()
		super().tearDownClass()

	def set_policy(self, policy):
		frappe.db.set_single_value("Cloudy Settings", "registration_policy", policy)
		frappe.clear_document_cache("Cloudy Settings", "Cloudy Settings")


class TestRecoveryFlow(FlowCase):
	def test_same_answer_and_single_use(self):
		email = make_user()
		known = call("POST", "auth/recovery", {"email": email})
		unknown = call("POST", "auth/recovery", {"email": address("nobody")})
		self.assertEqual(known, unknown)
		self.assertEqual(known[0], 202)
		token = last_token(email)
		self.assertEqual(call("POST", "auth/recovery/check", {"token": token})[1]["email"], email)
		epoch = accounts.get_account(email).session_epoch
		self.assertEqual(
			call("POST", "auth/recovery/complete", {"token": token, "password": NEW_PASSWORD})[0], 200
		)
		self.assertEqual(credentials.verify(email, NEW_PASSWORD), email)
		self.assertGreater(accounts.get_account(email).session_epoch, epoch)
		status, body = call("POST", "auth/recovery/complete", {"token": token, "password": PASSWORD})
		self.assertEqual((status, body["code"]), (410, "link_invalid"))

	def test_link_points_to_configured_public_url(self):
		email = make_user()
		call("POST", "auth/recovery", {"email": email})
		body = mail.captured(email)[0]["body"]
		self.assertIn(frappe.conf.cloudy_public_url + "/reset#token=", body)

	def test_weak_password_does_not_consume_the_link(self):
		email = make_user()
		call("POST", "auth/recovery", {"email": email})
		token = last_token(email)
		self.assertEqual(
			call("POST", "auth/recovery/complete", {"token": token, "password": "weak"})[1]["code"],
			"weak_password",
		)
		self.assertEqual(
			call("POST", "auth/recovery/complete", {"token": token, "password": NEW_PASSWORD})[0], 200
		)


class TestInvitationFlow(FlowCase):
	def invite(self, email, **kw):
		frappe.set_user("Administrator")
		doc, raw, _ = invitations.create(
			email, kw.get("apps", {"lens": True, "drive": True}), kw.get("admin", False), "Administrator"
		)
		frappe.set_user("Guest")
		return doc, raw

	def test_accept_once(self):
		email = address("invitee")
		_, raw = self.invite(email, apps={"lens": False, "drive": True})
		self.assertEqual(
			call("POST", "auth/invitations/check", {"token": raw})[1]["apps"],
			{"lens": False, "drive": True, "basket": False, "agenda": False, "tempo": False, "flow": False},
		)
		status, body = call(
			"POST", "auth/invitations/accept", {"token": raw, "full_name": "In Vitee", "password": PASSWORD}
		)
		self.assertEqual(status, 201, body)
		access = accounts.access(email)
		# Exactly what was invited; apps added later (Basket, Agenda, Tempo) are never granted automatically.
		self.assertEqual(
			(access["apps"], access["admin"]),
			(
				{
					"lens": False,
					"drive": True,
					"basket": False,
					"agenda": False,
					"tempo": False,
					"flow": False,
				},
				False,
			),
		)
		self.assertTrue(accounts.get_account(email).email_verified)
		self.assertEqual(
			call("POST", "auth/invitations/accept", {"token": raw, "full_name": "X", "password": PASSWORD})[
				0
			],
			410,
		)

	def test_new_apps_are_granted_only_when_invited(self):
		# D-190: an invitation can grant Basket, Agenda and Tempo; only what the administrator ticked.
		email = address("invitee")
		doc, raw = self.invite(email, apps={"lens": True, "drive": False, "basket": True, "tempo": True})
		self.assertEqual(json.loads(doc.grant_apps), ["basket", "tempo"])
		self.assertEqual((doc.grant_lens, doc.grant_drive), (1, 0), "Lens and Drive keep their own columns")
		call("POST", "auth/invitations/accept", {"token": raw, "full_name": "In Vitee", "password": PASSWORD})
		self.assertEqual(
			accounts.access(email, effective=False)["apps"],  # granted roles; the apps may be off
			{"lens": True, "drive": False, "basket": True, "agenda": False, "tempo": True, "flow": False},
		)

	def test_invitation_from_before_the_new_apps_still_works(self):
		# Rows created before `grant_apps` existed have it empty: they grant Lens and Drive as stored, nothing else.
		email = address("invitee")
		doc, raw = self.invite(email, apps={"lens": True, "drive": True})
		frappe.db.set_value("Cloudy Invitation", doc.name, "grant_apps", None)
		self.assertEqual(
			call("POST", "auth/invitations/check", {"token": raw})[1]["apps"],
			{"lens": True, "drive": True, "basket": False, "agenda": False, "tempo": False, "flow": False},
		)
		status, _ = call(
			"POST", "auth/invitations/accept", {"token": raw, "full_name": "Old Invite", "password": PASSWORD}
		)
		self.assertEqual(status, 201)
		self.assertEqual(
			accounts.access(email, effective=False)["apps"],
			{"lens": True, "drive": True, "basket": False, "agenda": False, "tempo": False, "flow": False},
		)

	def test_only_administrators_invite_with_apps(self):
		member = make_user("invmember")
		status, _ = call(
			"POST",
			"admin/invitations",
			{"email": address("invitee"), "apps": {"basket": True}},
			as_user=member,
		)
		self.assertEqual(status, 403)

	def test_revoked_and_expired(self):
		email = address("invitee")
		doc, raw = self.invite(email)
		invitations.revoke(doc, "Administrator")
		self.assertEqual(call("POST", "auth/invitations/check", {"token": raw})[0], 410)
		doc, raw = self.invite(email)
		doc.db_set("expires_at", now_datetime() - timedelta(seconds=1))
		self.assertEqual(invitations.status_of(doc), "expired")
		self.assertEqual(
			call("POST", "auth/invitations/accept", {"token": raw, "full_name": "X", "password": PASSWORD})[
				0
			],
			410,
		)

	def test_policy_admin_disables_acceptance(self):
		_, raw = self.invite(address("invitee"))
		self.set_policy("admin")
		self.assertEqual(
			call("POST", "auth/invitations/accept", {"token": raw, "full_name": "X", "password": PASSWORD})[
				1
			]["code"],
			"registration_closed",
		)

	def test_existing_account_cannot_be_invited(self):
		email = make_user()
		with self.assertRaises(Exception):
			self.invite(email)


class TestRegistrationFlow(FlowCase):
	def test_closed_unless_open(self):
		for policy in ("invitation", "admin"):
			self.set_policy(policy)
			self.assertEqual(
				call("POST", "auth/register", {"email": address(), "full_name": "X"})[1]["code"],
				"registration_closed",
			)

	def test_verification_creates_the_account(self):
		self.set_policy("open")
		email = address("reg")
		self.assertEqual(call("POST", "auth/register", {"email": email, "full_name": "Reg Person"})[0], 202)
		self.assertFalse(frappe.db.exists("User", email))
		token = last_token(email)
		status, body = call("POST", "auth/register/complete", {"token": token, "password": PASSWORD})
		self.assertEqual(status, 201, body)
		self.assertEqual(frappe.db.get_value("User", email, "full_name"), "Reg Person")
		self.assertEqual(accounts.get_account(email).created_via, "registration")
		self.assertEqual(
			call("POST", "auth/register/complete", {"token": token, "password": PASSWORD})[0], 410
		)

	def test_existing_address_gets_a_notice_not_a_link(self):
		self.set_policy("open")
		email = make_user()
		self.assertEqual(call("POST", "auth/register", {"email": email, "full_name": "X"})[0], 202)
		self.assertEqual(mail.captured(email)[0]["template"], "account_exists")
		self.assertIsNone(LINK.search(mail.captured(email)[0]["body"]))


class TestActivationFlow(FlowCase):
	def test_admin_created_account(self):
		admin = make_user("admin", admin=True)
		email = address("created")
		status, body = call(
			"POST", "admin/users", {"email": email, "full_name": "Made By Admin"}, as_user=admin
		)
		self.assertEqual(status, 201, body)
		self.assertIsNone(credentials.verify(email, PASSWORD))
		token = LINK.search(body["activation_url"]).group(1)
		self.assertEqual(
			call("POST", "auth/activation/complete", {"token": token, "password": PASSWORD})[0], 200
		)
		self.assertEqual(credentials.verify(email, PASSWORD), email)
		self.assertEqual(
			call("POST", "auth/activation/complete", {"token": token, "password": PASSWORD})[0], 410
		)


class TestMailSafety(IntegrationTestCase):
	def test_capture_is_refused_in_production(self):
		original = frappe.conf.get("cloudy_environment")
		frappe.conf.cloudy_environment = "production"
		try:
			self.assertEqual(mail.mode(), "disabled")
			self.assertFalse(mail.send("x@cloudy-test.example", "password_reset", link="l", expires="e"))
		finally:
			frappe.conf.cloudy_environment = original
