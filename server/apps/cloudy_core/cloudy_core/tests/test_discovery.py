import json
from pathlib import Path

import frappe
from frappe.tests import IntegrationTestCase

from cloudy_core.api.openapi import build
from cloudy_core.api.router import get_router
from cloudy_core.tests.utils import call


class TestDiscovery(IntegrationTestCase):
	def test_public_discovery(self):
		frappe.set_user("Guest")
		status, body = call("GET", "discovery")
		frappe.set_user("Administrator")
		self.assertEqual(status, 200)
		self.assertEqual(body["service"], "cloudy")
		self.assertEqual([a["id"] for a in body["apps"]], ["lens", "drive"])
		self.assertEqual(
			body["registration"]["policy"], frappe.get_cached_doc("Cloudy Settings").registration_policy
		)
		self.assertFalse(body["capabilities"]["storage"]["ready"])
		self.assertEqual(
			{
				k: body["auth"]["oauth"][k]
				for k in ("enabled", "flow", "code_challenge_methods", "token_endpoint", "ui_locales_supported")
			},
			{
				"enabled": True,
				"flow": "authorization_code_pkce_s256",
				"code_challenge_methods": ["S256"],
				"token_endpoint": "/api/cloudy/v1/oauth/token",
				"ui_locales_supported": ["en", "fr", "ar"],
			},
		)
		for page in body["pages"].values():
			self.assertTrue(page["path"].startswith("/"))
		self.assertNotIn("@", json.dumps(body))  # no account data

	def test_launcher_shows_exactly_lens_and_drive(self):
		status, body = call("GET", "apps")
		self.assertEqual(status, 200)
		self.assertEqual([a["id"] for a in body["apps"]], ["lens", "drive"])


class TestOpenApi(IntegrationTestCase):
	def test_every_route_is_described(self):
		document = build()
		described = {(method.upper(), path) for path, item in document["paths"].items() for method in item}
		public = [r for r in get_router().routes if r.access != "service"]
		registered = {(r.method, "/" + r.path) for r in public}
		self.assertEqual(described, registered)
		for route in public:
			operation = document["paths"]["/" + route.path][route.method.lower()]
			self.assertTrue(operation["summary"], route.path)
			if route.body is not None:
				self.assertEqual(
					operation["requestBody"]["content"]["application/json"]["schema"], route.body
				)

	def test_committed_description_matches_the_implementation(self):
		# docs/api/openapi.json in the repository must be regenerated (cloudy.sh openapi) with the code.
		repo = Path(frappe.get_app_path("cloudy_core")).resolve().parents[3]
		committed = repo / "docs" / "api" / "openapi.json"
		if not committed.exists():
			self.skipTest("repository checkout not available")
		self.assertEqual(json.loads(committed.read_text()), json.loads(json.dumps(build())))
