import json
from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from cloudy_core.api.router import ApiError, ApiResponse, Route, Router, get_router
from cloudy_core.identity import twofactor

TEST_USER = "router-test@cloudy.test"


def _json(response):
	return json.loads(response.get_data(as_text=True))


def _ok(request):
	return {"route": request.route, "params": dict(request.params), "user": request.user}


class TestRouteDefinition(IntegrationTestCase):
	def test_rejects_unknown_method(self):
		with self.assertRaises(ValueError):
			Route("TRACE", "x", _ok)

	def test_rejects_unsafe_paths(self):
		for path in ("", "/x", "x/", "a//b", "a/../b", "a/.hidden", "a b", "a/{Bad}"):
			with self.subTest(path=path), self.assertRaises(ValueError):
				Route("GET", path, _ok)

	def test_default_access_requires_a_user(self):
		self.assertEqual(Route("GET", "x", _ok).access, "user")

	def test_rejects_ambiguous_duplicates(self):
		with self.assertRaises(ValueError):
			Router([Route("GET", "files/{id}", _ok), Route("GET", "files/{file_id}", _ok)])

	def test_installed_apps_register_valid_routes(self):
		paths = {(r.method, r.path) for r in get_router().routes}
		self.assertIn(("GET", "health/live"), paths)
		self.assertIn(("GET", "health/ready"), paths)
		self.assertIn(("GET", "session"), paths)
		self.assertIn(("POST", "auth/login"), paths)
		self.assertIn(("GET", "lens/status"), paths)
		self.assertIn(("GET", "drive/status"), paths)

	def test_get_routes_cannot_declare_a_body(self):
		with self.assertRaises(ValueError):
			Route("GET", "x", _ok, body={"type": "object"})


class TestRouterDispatch(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		if not frappe.db.exists("User", TEST_USER):
			frappe.get_doc(
				{
					"doctype": "User",
					"email": TEST_USER,
					"first_name": "Router",
					"user_type": "Website User",
					"send_welcome_email": 0,
				}
			).insert(ignore_permissions=True)
		cls.router = Router(
			[
				Route("GET", "public", _ok, access="guest"),
				Route("GET", "private", _ok),
				Route("GET", "admin", _ok, access="admin"),
				Route("GET", "items/{item_id}", _ok, access="guest"),
				Route("POST", "items/{item_id}", _ok, access="guest"),
				Route(
					"GET",
					"created",
					lambda r: ApiResponse({"done": True}, 201, {"ETag": '"v1"'}),
					access="guest",
				),
				Route(
					"GET",
					"conflict",
					lambda r: _raise(ApiError(412, "version_conflict", "Version conflict", current=7)),
					access="guest",
				),
				Route("GET", "crash", lambda r: 1 / 0, access="guest"),
				Route(
					"GET", "missing", lambda r: frappe.get_doc("User", "nobody@cloudy.test"), access="guest"
				),
			]
		)

	def tearDown(self):
		frappe.set_user("Administrator")

	def test_snapshot_conflicts_run_the_request_again(self):
		calls = []

		def flaky(request):
			calls.append(1)
			if len(calls) < 3:
				raise frappe.QueryDeadlockError("1020 Record has changed since last read")
			return {"attempts": len(calls)}

		def stuck(request):
			raise frappe.QueryDeadlockError("1020 Record has changed since last read")

		router = Router(
			[Route("GET", "flaky", flaky, access="guest"), Route("GET", "stuck", stuck, access="guest")]
		)
		frappe.set_user("Guest")
		response = router.handle("GET", "flaky")
		self.assertEqual((response.status_code, _json(response)), (200, {"attempts": 3}))
		self.assertEqual(router.handle("GET", "stuck").status_code, 500, "gives up after three attempts")

	def test_guest_route(self):
		frappe.set_user("Guest")
		response = self.router.handle("GET", "public")
		self.assertEqual(response.status_code, 200)
		self.assertEqual(response.mimetype, "application/json")
		self.assertEqual(response.headers["Cache-Control"], "no-store")
		self.assertTrue(response.headers["X-Request-Id"])
		self.assertEqual(_json(response)["user"], "Guest")

	def test_guest_is_refused_on_user_route(self):
		frappe.set_user("Guest")
		response = self.router.handle("GET", "private")
		self.assertEqual(response.status_code, 401)
		self.assertEqual(response.mimetype, "application/problem+json")
		self.assertEqual(_json(response)["code"], "authentication_required")

	def test_user_route(self):
		frappe.set_user(TEST_USER)
		response = self.router.handle("GET", "private")
		self.assertEqual(response.status_code, 200)
		self.assertEqual(_json(response)["user"], TEST_USER)

	def test_admin_route_refuses_ordinary_users(self):
		frappe.set_user(TEST_USER)
		self.assertEqual(self.router.handle("GET", "admin").status_code, 403)
		frappe.set_user("Guest")
		self.assertEqual(self.router.handle("GET", "admin").status_code, 401)
		frappe.set_user("Administrator")
		self.assertEqual(_json(self.router.handle("GET", "admin"))["code"], "two_factor_required")
		twofactor._set_flag("Administrator", True)
		try:
			self.assertEqual(self.router.handle("GET", "admin").status_code, 200)
		finally:
			twofactor._set_flag("Administrator", False)

	def test_path_parameters(self):
		response = self.router.handle("GET", "items/abc-123")
		self.assertEqual(_json(response)["params"], {"item_id": "abc-123"})

	def test_unknown_route_and_traversal_are_not_found(self):
		for path in ("nope", "items", "items/a/b", "items/..", "../public", "", "public/../admin"):
			with self.subTest(path=path):
				response = self.router.handle("GET", path)
				self.assertEqual(response.status_code, 404)
				self.assertEqual(_json(response)["code"], "not_found")

	def test_wrong_method_lists_allowed_methods(self):
		response = self.router.handle("DELETE", "items/1")
		self.assertEqual(response.status_code, 405)
		self.assertEqual(response.headers["Allow"], "GET, POST")

	def test_explicit_status_and_headers(self):
		response = self.router.handle("GET", "created")
		self.assertEqual(response.status_code, 201)
		self.assertEqual(response.headers["ETag"], '"v1"')

	def test_api_error_is_problem_json_with_extensions(self):
		response = self.router.handle("GET", "conflict", request_id="req-1")
		body = _json(response)
		self.assertEqual(response.status_code, 412)
		self.assertEqual(body["code"], "version_conflict")
		self.assertEqual(body["current"], 7)
		self.assertEqual(body["request_id"], "req-1")
		self.assertTrue(body["type"].endswith("/version_conflict"))

	def test_missing_document_is_not_found(self):
		self.assertEqual(self.router.handle("GET", "missing").status_code, 404)

	def test_unexpected_error_hides_details_and_rolls_back(self):
		with (
			patch.object(frappe.db, "rollback", wraps=frappe.db.rollback) as rollback,
			patch.object(frappe, "log_error") as log_error,
			patch.object(frappe.db, "commit"),
		):
			response = self.router.handle("GET", "crash", request_id="req-crash")
		body = _json(response)
		self.assertEqual(response.status_code, 500)
		self.assertEqual(body["code"], "internal_error")
		self.assertNotIn("ZeroDivision", response.get_data(as_text=True))
		rollback.assert_called()
		log_error.assert_called_once()
		self.assertIn("req-crash", log_error.call_args.kwargs["title"])


def _raise(error):
	raise error


class TestRouterValidationAndAccess(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		from cloudy_core.api.schema import obj, string

		cls.router = Router(
			[
				Route("POST", "things", _ok, access="guest", body=obj({"name": string(1, 5)}, ("name",))),
				Route("GET", "things/{thing_id}", _ok, access="guest"),
				Route("GET", "things/latest", lambda r: {"literal": True}, access="guest"),
				Route("GET", "lens-only", _ok, app="lens"),
				Route(
					"GET", "q", lambda r: dict(r.query), access="guest", query=obj({"n": {"type": "integer"}})
				),
			]
		)

	def tearDown(self):
		frappe.set_user("Administrator")

	def test_body_validation(self):
		response = self.router.handle("POST", "things", body={"name": "too long", "x": 1})
		body = _json(response)
		self.assertEqual((response.status_code, body["code"]), (400, "validation_error"))
		self.assertEqual({e["field"] for e in body["errors"]}, {"name", "x"})
		self.assertEqual(self.router.handle("POST", "things", body={"name": "ok"}).status_code, 200)
		self.assertEqual(self.router.handle("POST", "things").status_code, 400)

	def test_literal_segments_win_over_parameters(self):
		self.assertEqual(_json(self.router.handle("GET", "things/latest")), {"literal": True})
		self.assertEqual(_json(self.router.handle("GET", "things/abc"))["params"], {"thing_id": "abc"})

	def test_query_is_typed(self):
		self.assertEqual(_json(self.router.handle("GET", "q", query={"n": "3"})), {"n": 3})
		self.assertEqual(self.router.handle("GET", "q", query={"n": "x"}).status_code, 400)
		self.assertEqual(self.router.handle("GET", "q", query={"other": "1"}).status_code, 400)

	def test_app_access_requires_the_app_role(self):
		frappe.set_user(TEST_USER)
		response = self.router.handle("GET", "lens-only")
		self.assertEqual((response.status_code, _json(response)["code"]), (403, "app_access_denied"))
		frappe.set_user("Administrator")
		self.assertEqual(self.router.handle("GET", "lens-only").status_code, 200)

	def test_internal_errors_log_tracebacks_without_local_variables(self):
		router = Router([Route("GET", "boom", lambda r: 1 / 0, access="guest")])
		with patch.object(frappe, "log_error") as log_error, patch.object(frappe.db, "commit"):
			router.handle("GET", "boom")
		self.assertNotIn("Locals", log_error.call_args.kwargs["message"])
		self.assertIn("ZeroDivisionError", log_error.call_args.kwargs["message"])
