"""Lock-screen alerts through APNs (cloudy_core.push), against a mock APNs (httpx.MockTransport) and a throwaway
signing key: no Apple credentials, synthetic accounts only."""

import json
import os
import tempfile
from unittest import mock

import frappe
import httpx
import jwt
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from frappe.tests import IntegrationTestCase

from cloudy_core import notifications, push
from cloudy_core.identity import devices
from cloudy_core.tests.utils import cleanup, make_user

TOKEN_A = "a" * 64
TOKEN_B = "b" * 64


class TestPush(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.key = ec.generate_private_key(ec.SECP256R1())
		handle, cls.key_file = tempfile.mkstemp(suffix=".p8")
		with os.fdopen(handle, "wb") as out:
			out.write(
				cls.key.private_bytes(
					serialization.Encoding.PEM,
					serialization.PrivateFormat.PKCS8,
					serialization.NoEncryption(),
				)
			)

	@classmethod
	def tearDownClass(cls):
		os.unlink(cls.key_file)
		cleanup()
		super().tearDownClass()

	def setUp(self):
		self.user = make_user("push")
		self.device = devices.register_app(
			self.user, "Test iPhone", "cloudy-ios", "fam-" + frappe.generate_hash(8)
		)
		frappe.db.commit()
		self.conf = {
			"key_file": self.key_file,
			"key_id": "KEY1234567",
			"team_id": "TEAM123456",
			"topic": "ch.example.cloudy",
			"environment": "development",
		}
		patcher = mock.patch.dict(frappe.conf, {"cloudy_apns": self.conf})
		patcher.start()
		self.addCleanup(patcher.stop)
		frappe.cache().delete_keys("cloudy:apns-jwt:")

	def _send(
		self,
		handler,
		notification="n1",
		kind="security.password.changed",
		category="security",
		link="/account?tab=security",
	):
		seen = []

		def respond(request):
			seen.append(request)
			return handler(request, len(seen))

		result = push.send(
			self.user, notification, kind, category, link, None, transport=httpx.MockTransport(respond)
		)
		return result, seen

	def test_off_without_configuration_or_key(self):
		self.assertTrue(push.enabled())
		with mock.patch.dict(frappe.conf, {"cloudy_apns": {**self.conf, "key_file": "/nonexistent/key.p8"}}):
			self.assertFalse(push.enabled())
		with mock.patch.dict(frappe.conf, {"cloudy_apns": {**self.conf, "environment": "staging"}}):
			self.assertFalse(push.enabled())
		with mock.patch.dict(frappe.conf, {"cloudy_apns": None}):
			self.assertFalse(push.enabled())
			self.assertEqual(
				push.send(self.user, "n", "security.password.changed", "security", None, None),
				{"sent": 0, "removed": 0, "failed": 0},
			)

	def test_register_validates_and_one_device_holds_a_token(self):
		self.assertFalse(push.register(self.user, self.device, "not-hex", "development"))
		self.assertFalse(push.register(self.user, self.device, TOKEN_A, "staging"))
		self.assertTrue(push.register(self.user, self.device, TOKEN_A.upper(), "development"))
		self.assertEqual(frappe.db.get_value(push.DOCTYPE, {"device": self.device}, "token"), TOKEN_A)
		self.assertTrue(push.register(self.user, self.device, TOKEN_B, "production"))
		self.assertEqual(frappe.db.count(push.DOCTYPE, {"device": self.device}), 1)
		# A reinstall registers the same token from a new device record: the old row gives it up.
		other = devices.register_app(self.user, "Reinstalled", "cloudy-ios", "fam-" + frappe.generate_hash(8))
		self.assertTrue(push.register(self.user, other, TOKEN_B, "production"))
		self.assertFalse(push.registered(self.device))
		self.assertTrue(push.registered(other))

	def test_payload_names_the_kind_only(self):
		body = push.payload("n1", "drive.share.received", "sharing", "/drive/shared")
		self.assertEqual(
			body["aps"]["alert"], {"title-loc-key": "push.drive_share_received", "loc-key": "push.body"}
		)
		self.assertEqual(body["link"], "/drive/shared")
		self.assertEqual(set(body), {"aps", "kind", "id", "link"})
		self.assertNotIn(
			"link", push.payload("n1", "drive.share.received", "sharing", "https://evil.example/")
		)
		self.assertNotIn("link", push.payload("n1", "drive.share.received", "sharing", "//evil.example/"))

	def test_send_signs_and_addresses_apns(self):
		push.register(self.user, self.device, TOKEN_A, "development")
		frappe.db.commit()
		result, seen = self._send(lambda request, n: httpx.Response(200))
		self.assertEqual(result, {"sent": 1, "removed": 0, "failed": 0})
		request = seen[0]
		self.assertEqual(str(request.url), f"https://api.sandbox.push.apple.com/3/device/{TOKEN_A}")
		self.assertEqual(request.headers["apns-topic"], "ch.example.cloudy")
		self.assertEqual(request.headers["apns-push-type"], "alert")
		self.assertEqual(request.headers["apns-priority"], "10")  # security notices
		self.assertEqual(len(request.headers["apns-collapse-id"]), 32)
		token = request.headers["authorization"].removeprefix("bearer ")
		header = jwt.get_unverified_header(token)
		self.assertEqual((header["alg"], header["kid"]), ("ES256", "KEY1234567"))
		claims = jwt.decode(token, self.key.public_key(), algorithms=["ES256"])
		self.assertEqual(claims["iss"], "TEAM123456")
		body = json.loads(request.content)
		self.assertEqual(body["aps"]["alert"]["title-loc-key"], "push.security_password_changed")
		self.assertNotIn("title", body["aps"]["alert"])
		self.assertIsNotNone(frappe.db.get_value(push.DOCTYPE, {"device": self.device}, "last_sent_at"))

		# The signing token is reused, not renewed per message.
		_, again = self._send(lambda request, n: httpx.Response(200))
		self.assertEqual(again[0].headers["authorization"], request.headers["authorization"])

	def test_dead_tokens_are_removed_and_failures_counted(self):
		push.register(self.user, self.device, TOKEN_A, "development")
		frappe.db.commit()
		result, _ = self._send(lambda r, n: httpx.Response(500, json={"reason": "InternalServerError"}))
		self.assertEqual(result["failed"], 1)
		self.assertEqual(frappe.db.get_value(push.DOCTYPE, {"device": self.device}, "failures"), 1)
		result, _ = self._send(lambda r, n: httpx.Response(410, json={"reason": "Unregistered"}))
		self.assertEqual(result["removed"], 1)
		self.assertFalse(push.registered(self.device))
		push.register(self.user, self.device, TOKEN_A, "development")
		frappe.db.commit()
		result, _ = self._send(lambda r, n: httpx.Response(400, json={"reason": "BadDeviceToken"}))
		self.assertEqual(result["removed"], 1)

	def test_expired_provider_token_is_renewed_once(self):
		push.register(self.user, self.device, TOKEN_A, "development")
		frappe.db.commit()

		def handler(request, n):
			return (
				httpx.Response(403, json={"reason": "ExpiredProviderToken"})
				if n == 1
				else httpx.Response(200)
			)

		# ECDSA signatures are randomized: a renewed token differs even within the same second.
		result, seen = self._send(handler)
		self.assertEqual((result["sent"], len(seen)), (1, 2))
		self.assertNotEqual(seen[0].headers["authorization"], seen[1].headers["authorization"])

	def test_notifications_queue_a_push_only_when_wanted(self):
		with mock.patch("cloudy_core.push.frappe.enqueue") as enqueue:
			notifications.notify(self.user, "security.password.changed")
			enqueue.assert_not_called()  # no registered device
			push.register(self.user, self.device, TOKEN_A, "development")
			notifications.notify(self.user, "security.password.changed", link="/account?tab=security")
			self.assertEqual(enqueue.call_count, 1)
			self.assertEqual(enqueue.call_args.kwargs["kind"], "security.password.changed")
			self.assertTrue(enqueue.call_args.kwargs["enqueue_after_commit"])
			notifications.set_preferences(self.user, {"sharing": False})
			notifications.notify(self.user, "drive.share.received", {"owner": "Ada", "name": "Plans"})
			self.assertEqual(enqueue.call_count, 1)  # category off: no notification, no push
			with mock.patch.dict(frappe.conf, {"cloudy_apns": None}):
				notifications.notify(self.user, "security.password.changed")
			self.assertEqual(enqueue.call_count, 1)  # push not set up

	def test_revoking_the_device_stops_alerts(self):
		push.register(self.user, self.device, TOKEN_A, "development")
		devices.revoke(frappe.get_doc("Cloudy Device", self.device), reason="test")
		self.assertFalse(push.registered(self.device))

	def test_discovery_lists_push_when_set_up(self):
		from cloudy_core.api.discovery import _capabilities

		self.assertIn("push", _capabilities()["features"])
		with mock.patch.dict(frappe.conf, {"cloudy_apns": None}):
			self.assertNotIn("push", _capabilities()["features"])

	def test_api_is_for_app_devices_only(self):
		from cloudy_core.tests.utils import call

		status, body = call("GET", "account/devices/current/push", as_user=self.user)
		self.assertEqual((status, body["code"] if body else None), (403, "app_only"))
		status, _ = call(
			"PUT",
			"account/devices/current/push",
			{"token": TOKEN_A, "environment": "development"},
			as_user=self.user,
		)
		self.assertEqual(status, 403)
		previous = frappe.session.user
		frappe.set_user(self.user)  # as an app request: its session carries the device
		frappe.session.data["cloudy_device"] = self.device
		frappe.local.cloudy_app_token = frappe._dict(device=self.device)
		try:
			status, body = call(
				"PUT",
				"account/devices/current/push",
				{"token": TOKEN_A, "environment": "development"},
			)
			self.assertEqual((status, body), (200, {"available": True, "registered": True}))
			status, body = call("GET", "account/devices/current/push")
			self.assertEqual(body, {"available": True, "registered": True})
			status, _ = call("DELETE", "account/devices/current/push")
			self.assertEqual(status, 204)
			self.assertFalse(push.registered(self.device))
		finally:
			frappe.session.data.pop("cloudy_device", None)
			frappe.local.cloudy_app_token = None
			frappe.set_user(previous)
