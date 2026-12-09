import json
from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from cloudy_core.api import health
from cloudy_core.api.router import Router


def _get(path):
	response = Router(health.ROUTES).handle("GET", path)
	return response.status_code, json.loads(response.get_data(as_text=True))


class TestHealth(IntegrationTestCase):
	def tearDown(self):
		frappe.set_user("Administrator")

	def test_live_is_public(self):
		frappe.set_user("Guest")
		self.assertEqual(_get("health/live"), (200, {"status": "ok"}))

	def test_ready_checks_database_cache_and_queue(self):
		frappe.set_user("Guest")
		_status, body = _get("health/ready")
		self.assertEqual(set(body["checks"]), {"database", "cache", "queue", "workers"})
		for name in ("database", "cache", "queue"):
			self.assertEqual(body["checks"][name], "ok", name)

	def test_ready_fails_closed_when_a_dependency_fails(self):
		with patch.object(health, "_queue", side_effect=ConnectionError("down")):
			status, body = _get("health/ready")
		self.assertEqual(status, 503)
		self.assertEqual(body["status"], "not_ready")
		self.assertEqual(body["checks"]["queue"], "unavailable")
		# Exception details are never exposed by the public endpoint.
		self.assertNotIn("down", json.dumps(body))

	def test_ready_requires_a_worker(self):
		with patch.object(health, "get_workers", return_value=[]):
			status, body = _get("health/ready")
		self.assertEqual(status, 503)
		self.assertEqual(body["checks"]["workers"], "unavailable")
