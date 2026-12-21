import json
from pathlib import Path

import frappe
from frappe.tests import IntegrationTestCase

from cloudy_core import apps as app_registry
from cloudy_core.api.openapi import build, build_transfer
from cloudy_core.api.router import get_router
from cloudy_core.tests.utils import call


class TestDiscovery(IntegrationTestCase):
	def test_client_builds_come_from_the_installation(self):
		frappe.set_user("Guest")
		keys = ("cloudy_ios_minimum_build", "cloudy_ios_latest_build", "cloudy_ios_update_url")
		saved = {k: frappe.conf.get(k) for k in keys}
		try:
			for k in keys:
				frappe.conf.pop(k, None)
			self.assertEqual(
				call("GET", "discovery")[1]["clients"],
				{"ios": {"minimum_build": None, "latest_build": None, "update_url": None}},
			)
			frappe.conf.update(
				cloudy_ios_minimum_build=92,
				cloudy_ios_latest_build="95",
				cloudy_ios_update_url="https://apps.apple.com/app/id1",
			)
			self.assertEqual(
				call("GET", "discovery")[1]["clients"]["ios"],
				{"minimum_build": 92, "latest_build": 95, "update_url": "https://apps.apple.com/app/id1"},
			)
			# Only App Store links, only positive builds.
			frappe.conf.update(cloudy_ios_minimum_build="-3", cloudy_ios_update_url="https://example.com/x")
			ios = call("GET", "discovery")[1]["clients"]["ios"]
			self.assertEqual((ios["minimum_build"], ios["update_url"]), (None, None))
		finally:
			for k in keys:
				frappe.conf.pop(k, None)
				if saved[k] is not None:
					frappe.conf[k] = saved[k]
			frappe.set_user("Administrator")

	def test_public_discovery(self):
		frappe.set_user("Guest")
		status, body = call("GET", "discovery")
		frappe.set_user("Administrator")
		self.assertEqual(status, 200)
		self.assertEqual(body["service"], "cloudy")
		# Every installed app in launcher order; apps added later start off (D-189).
		self.assertEqual([a["id"] for a in body["apps"]], [a["id"] for a in app_registry.registry()])
		self.assertEqual([a["id"] for a in body["apps"][:2]], ["lens", "drive"])
		self.assertEqual({a["id"]: a["enabled"] for a in body["apps"]}, app_registry.states())
		self.assertEqual(
			body["registration"]["policy"], frappe.get_cached_doc("Cloudy Settings").registration_policy
		)
		self.assertFalse(body["capabilities"]["storage"]["ready"])
		# CLD-03: the pages promise a reset e-mail only when mail can be delivered.
		from cloudy_core import mail

		self.assertEqual(body["capabilities"]["account_email"], mail.mode() != "disabled")
		saved = frappe.conf.get("cloudy_mail_mode")
		try:
			frappe.conf["cloudy_mail_mode"] = "disabled"
			frappe.set_user("Guest")
			self.assertFalse(call("GET", "discovery")[1]["capabilities"]["account_email"])
		finally:
			frappe.set_user("Administrator")
			frappe.conf.pop("cloudy_mail_mode", None)
			if saved is not None:
				frappe.conf["cloudy_mail_mode"] = saved
		# Optional contracts, named per app, so newer clients hide what an older server lacks.
		self.assertIn("storage_summary_v2", body["capabilities"]["features"])
		for app in body["apps"]:
			self.assertIsInstance(app["features"], list)
			for f in app["features"]:
				self.assertIn(f"{app['id']}.{f}", body["capabilities"]["features"])
		self.assertEqual(
			{
				k: body["auth"]["oauth"][k]
				for k in (
					"enabled",
					"flow",
					"code_challenge_methods",
					"token_endpoint",
					"ui_locales_supported",
				)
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

	def test_launcher_lists_the_installed_apps(self):
		status, body = call("GET", "apps")
		self.assertEqual(status, 200)
		self.assertEqual([a["id"] for a in body["apps"]], [a["id"] for a in app_registry.registry()])
		self.assertEqual([a["id"] for a in body["apps"][:2]], ["lens", "drive"])
		self.assertEqual({a["id"]: a["on"] for a in body["apps"]}, app_registry.states())


class TestOpenApi(IntegrationTestCase):
	def test_every_route_is_described(self):
		document = build()
		# The transfer service's own paths (served at the site root) are described separately.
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

	def test_typed_responses_bearer_and_transfer_paths(self):
		import jsonschema

		spec = build()
		typed = 0
		for path, item in spec["paths"].items():
			for method, op in item.items():
				if method in ("servers", "parameters"):
					continue
				# Native apps call every signed-in route with their OAuth token.
				if op["x-cloudy-access"] in ("user", "admin"):
					self.assertIn({"bearer": []}, op["security"], f"{method} {path}")
				for response in op["responses"].values():
					schema = response.get("content", {}).get("application/json", {}).get("schema")
					if schema:
						jsonschema.Draft202012Validator.check_schema(schema)
						typed += 1
		self.assertGreaterEqual(typed, 8)
		self.assertEqual(spec["components"]["securitySchemes"]["bearer"]["scheme"], "bearer")
		transfer = build_transfer()
		self.assertEqual(transfer["servers"], [{"url": "/"}])
		for path in ("/transfer/uploads/", "/transfer/uploads/{id}", "/transfer/download/{token}"):
			self.assertIn(path, transfer["paths"])
		self.assertIn("patch", transfer["paths"]["/transfer/uploads/{id}"])

		# Real answers match their schemas (the contract the apps decode).
		def check(route: str, body: dict):
			op = spec["paths"]["/" + route]["get"]
			jsonschema.validate(body, op["responses"]["200"]["content"]["application/json"]["schema"])

		frappe.set_user("Guest")
		check("discovery", call("GET", "discovery")[1])
		frappe.set_user("Administrator")
		check("apps", call("GET", "apps")[1])

	def test_committed_description_matches_the_implementation(self):
		# docs/api/openapi.json in the repository must be regenerated (cloudy.sh openapi) with the code.
		repo = Path(frappe.get_app_path("cloudy_core")).resolve().parents[3]
		committed = repo / "docs" / "api" / "openapi.json"
		if not committed.exists():
			self.skipTest("repository checkout not available")
		self.assertEqual(json.loads(committed.read_text()), json.loads(json.dumps(build())))
		transfer = committed.with_name("transfer.openapi.json")
		self.assertEqual(json.loads(transfer.read_text()), json.loads(json.dumps(build_transfer())))
