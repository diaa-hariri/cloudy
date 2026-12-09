import json

import frappe
from frappe.tests import IntegrationTestCase

from cloudy_core import audit
from cloudy_core.api.router import ApiError, Route, Router
from cloudy_core.tests.utils import call, cleanup, make_user


class TestAudit(IntegrationTestCase):
	@classmethod
	def tearDownClass(cls):
		cleanup()
		super().tearDownClass()

	def test_redaction_by_key_and_size(self):
		redacted = audit.redact(
			{
				"password": "p",
				"new_pwd": "p",
				"token": "t",
				"csrf_token": "c",
				"Authorization": "Bearer x",
				"cookie": "sid=1",
				"sid": "1",
				"otp_secret": "s",
				"code": "123456",
				"challenge": "c",
				"nested": {"api_key": "k", "fine": "ok"},
				"long": "x" * 1000,
				"list": [{"secret": "s"}],
			}
		)
		for key in (
			"password",
			"new_pwd",
			"token",
			"csrf_token",
			"Authorization",
			"cookie",
			"sid",
			"otp_secret",
			"code",
			"challenge",
		):
			self.assertEqual(redacted[key], audit.REDACTED, key)
		self.assertEqual(redacted["nested"], {"api_key": audit.REDACTED, "fine": "ok"})
		self.assertEqual(len(redacted["long"]), 300)
		self.assertEqual(redacted["list"], [{"secret": audit.REDACTED}])

	def test_record_and_flush(self):
		audit.discard()
		audit.record(
			"test.event", "failure", actor="someone", subject="target", password="hunter2", reason="x"
		)
		self.assertEqual(audit.flush(), 1)
		doc = frappe.get_last_doc("Cloudy Audit Event", filters={"event": "test.event"})
		self.assertEqual((doc.outcome, doc.actor, doc.subject), ("failure", "someone", "target"))
		self.assertEqual(json.loads(doc.details), {"password": audit.REDACTED, "reason": "x"})
		with self.assertRaises(ValueError):
			audit.record("x", "maybe")

	def test_failed_requests_keep_their_audit_events(self):
		def failing(_request):
			frappe.get_doc({"doctype": "Role", "role_name": "Cloudy Test Rollback Role"}).insert(
				ignore_permissions=True
			)
			audit.record("test.denied", "denied", subject="rollback-check")
			raise ApiError(403, "forbidden", "Forbidden")

		response = Router([Route("POST", "fail", failing, access="guest")]).handle("POST", "fail")
		self.assertEqual(response.status_code, 403)
		# The handler's own writes are rolled back, its audit event is not.
		self.assertFalse(frappe.db.exists("Role", "Cloudy Test Rollback Role"))
		self.assertTrue(
			frappe.db.exists("Cloudy Audit Event", {"event": "test.denied", "subject": "rollback-check"})
		)

	def test_append_only(self):
		audit.record("test.immutable")
		audit.flush()
		doc = frappe.get_last_doc("Cloudy Audit Event", filters={"event": "test.immutable"})
		doc.event = "changed"
		with self.assertRaises(frappe.PermissionError):
			doc.save(ignore_permissions=True)
		with self.assertRaises(frappe.PermissionError):
			frappe.delete_doc("Cloudy Audit Event", doc.name, ignore_permissions=True)

	def test_only_admins_can_read(self):
		user = make_user()
		self.assertFalse(frappe.has_permission("Cloudy Audit Event", "read", user=user))
		self.assertEqual(call("GET", "admin/audit-events", as_user=user)[0], 403)
		admin = make_user("admin", admin=True)
		status, body = call("GET", "admin/audit-events", query={"limit": "5"}, as_user=admin)
		self.assertEqual(status, 200)
		self.assertLessEqual(len(body["events"]), 5)
