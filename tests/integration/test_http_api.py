"""End-to-end tests of Cloudy Core through the edge (see support.py)."""

from __future__ import annotations

import json
import threading
import time
import unittest
from datetime import timedelta
from urllib.parse import quote

import frappe
import pyotp
import requests
from frappe.sessions import hash_sid
from frappe.utils import now_datetime

import support as s
from support import PASSWORD, Client, problem, without_request_id

# Apps added in D-190: never granted without being asked for, so off for every account in these tests.
NEW_APPS_OFF = {"basket": False, "agenda": False, "tempo": False, "flow": False}


def setUpModule():
	s.connect()


def tearDownModule():
	s.write_secrets_for_log_scan()
	s.cleanup()
	s.set_settings(registration_policy="invitation")
	frappe.destroy()


class Base(unittest.TestCase):
	def setUp(self):
		s.fresh()
		s.reset_limits()

	def signed_in(self, address, **kw) -> Client:
		client = Client()
		response = client.login(address, **kw)
		self.assertEqual(response.status_code, 200, response.text[:300])
		return client

	def admin(self) -> Client:
		address = s.make_user("admin", admin=True)
		return self.signed_in(address)


class TestDiscoveryAndHealth(Base):
	def test_well_known_discovery(self):
		response = Client().raw("GET", "/.well-known/cloudy")
		self.assertEqual(response.status_code, 200)
		body = response.json()
		self.assertEqual(body["service"], "cloudy")
		self.assertEqual(body["api"]["base"], "/api/cloudy/v1")
		# Lens and Drive first; Basket, Agenda and Tempo follow, off unless an administrator turned them on (D-189).
		self.assertEqual([a["id"] for a in body["apps"]], ["lens", "drive", "basket", "agenda", "tempo", "flow"])
		self.assertTrue(body["auth"]["oauth"]["enabled"])
		self.assertEqual(body["auth"]["oauth"]["code_challenge_methods"], ["S256"])
		self.assertIsInstance(body["capabilities"]["storage"]["ready"], bool)
		self.assertEqual(body["capabilities"]["transfer"]["protocol"], "tus/1.0.0")
		self.assertIn("sign_in", body["pages"])
		self.assertEqual(Client().raw("POST", "/.well-known/cloudy").status_code, 403)

	def test_health(self):
		self.assertEqual(Client().get("/health/live").json(), {"status": "ok"})
		ready = Client().get("/health/ready")
		self.assertEqual(ready.status_code, 200)
		self.assertEqual(ready.json()["status"], "ready")

	def test_openapi_matches_implementation(self):
		from cloudy_core.api.openapi import build

		served = Client().get("/openapi.json").json()
		self.assertEqual(served, json.loads(json.dumps(build())))
		self.assertIn("/auth/login", served["paths"])


class TestRoutingBoundaries(Base):
	PAGES = (
		"/",
		"/signin",
		"/register",
		"/invite",
		"/reset",
		"/recover",
		"/account",
		"/admin",
		"/lens",
	)

	def test_pages_are_cloudy_pages_with_strict_csp(self):
		for path in self.PAGES:
			response = Client().raw("GET", path)
			self.assertEqual(response.status_code, 200, path)
			self.assertIn("default-src 'none'", response.headers["Content-Security-Policy"])
			self.assertNotIn("frappe", response.text.lower(), path)
		emergency = Client().raw("GET", "/admin/emergency")
		self.assertIn("script-src 'self'", emergency.headers["Content-Security-Policy"])

	def test_guest_redirects_terminate_without_loops(self):
		for path, first_hop in (
			("/desk", "/admin/emergency?next=/desk"),
			("/app/user", "/admin/emergency?next=/app/user"),
			("/login", "/signin"),
			("/update-password", "/recover"),
			("/me", "/account"),
		):
			client = Client()
			response = client.raw("GET", path)
			self.assertEqual(response.status_code, 302, path)
			self.assertTrue(
				response.headers["Location"].endswith(first_hop),
				response.headers["Location"],
			)
			final = client.raw("GET", path, allow_redirects=True)
			self.assertEqual(final.status_code, 200, path)
			self.assertLessEqual(len(final.history), 2)

	def test_frappe_website_and_files_are_hidden(self):
		for path in (
			"/contact",
			"/blog",
			"/private/files/x.txt",
			"/backups/x",
			"/.well-known/openid-configuration",
		):
			self.assertEqual(Client().raw("GET", path).status_code, 404, path)

	def test_generic_frappe_api_is_unavailable_to_guests(self):
		for path in (
			"/api/method/frappe.auth.get_logged_user",
			"/api/resource/User",
			"/api/v2/document/User",
			"/api/method/frappe.core.doctype.user.user.reset_password",
			"/api/method/cloudy_core.api.v1.dispatch",
		):
			response = Client().raw("GET", path)
			self.assertEqual(response.status_code, 404, path)
			self.assertEqual(problem(response)["code"], "not_found")

	def test_native_frappe_sign_in_is_refused(self):
		client = Client()
		for path, body in (
			("/api/method/login", {"usr": "Administrator", "pwd": s.admin_password()}),
			(
				"/api/cloudy/v1/health/live",
				{"cmd": "login", "usr": "Administrator", "pwd": s.admin_password()},
			),
		):
			response = client.raw("POST", path, json=body)
			expected = (404, "not_found") if "cmd" in body else (401, "authentication_required")
			self.assertEqual((response.status_code, problem(response)["code"]), expected, path)
			self.assertIn(client.sid, (None, "Guest"))
		self.assertFalse(client.get("/session").json()["authenticated"])

	def test_cmd_parameter_never_reaches_frappe(self):
		signed_in = Client()
		signed_in.login(s.make_user(), device={"name": "Test laptop", "kind": "browser"})
		for client in (Client(), signed_in):
			# The edge drops the query of the health addresses: their normal answer.
			self.assertEqual(client.raw("GET", "/api/cloudy/v1/health/live?cmd=ping").json(), {"status": "ok"})
			calls = [client.raw("GET", "/api/cloudy/v1/session?cmd=ping")]
			for path in ("/api/cloudy/v1/health/live", "/api/cloudy/v1/session"):
				calls += [client.raw("POST", path, json={"cmd": "ping"}), client.raw("POST", path, data={"cmd": "ping"})]
			for call in calls:
				self.assertNotIn("pong", call.text, call.url)
				self.assertGreaterEqual(call.status_code, 400, call.url)

	def test_authorization_header_is_refused(self):
		for value in ("token abc:def", "Basic YWRtaW46YWRtaW4=", "Bearer xyz"):
			response = Client().get("/session", headers={"Authorization": value})
			self.assertEqual(response.status_code, 401)
			self.assertEqual(problem(response)["code"], "unsupported_authentication")

	def test_unknown_api_paths(self):
		self.assertEqual(problem(Client().get("/nope"))["code"], "not_found")
		self.assertEqual(Client().raw("GET", "/api/cloudy/v9/session").status_code, 404)
		self.assertEqual(problem(Client().call("PUT", "/session"))["code"], "method_not_allowed")


class TestSignIn(Base):
	def test_sign_in_session_and_cookies(self):
		address = s.make_user()
		client = Client()
		response = client.login(address, device={"name": "Test laptop", "kind": "browser"})
		self.assertEqual(response.status_code, 200)
		body = response.json()
		self.assertTrue(body["authenticated"])
		self.assertEqual(body["user"]["email"], address)
		self.assertEqual(body["apps"], {"lens": True, "drive": True, **NEW_APPS_OFF})
		self.assertFalse(body["admin"])
		self.assertTrue(body["session"]["expires_at"])
		sid = client.cookie_attributes("sid")
		self.assertTrue(sid.has_nonstandard_attr("HttpOnly"))
		self.assertEqual(sid.get_nonstandard_attr("SameSite"), "Lax")
		self.assertTrue(client.cookie_attributes("cloudy_device").has_nonstandard_attr("HttpOnly"))
		session = client.get("/session").json()
		self.assertEqual(session["session"]["device_id"], body["session"]["device_id"])
		devices = client.get("/account/devices").json()["devices"]
		self.assertEqual(devices[0]["name"], "Test laptop")

	def test_same_browser_reuses_its_device(self):
		address = s.make_user()
		client = self.signed_in(address)
		first = client.get("/session").json()["session"]["device_id"]
		client.post("/auth/logout")
		client.csrf = None
		self.assertEqual(client.login(address).status_code, 200)
		self.assertEqual(client.get("/session").json()["session"]["device_id"], first)
		self.assertEqual(len(client.get("/account/devices").json()["devices"]), 1)

	def test_failures_are_indistinguishable(self):
		active = s.make_user()
		disabled = s.make_user("disabled")
		frappe.db.set_value("User", disabled, "enabled", 0)
		non_cloudy = s.email("plain")
		frappe.get_doc(
			{
				"doctype": "User",
				"email": non_cloudy,
				"first_name": "Plain",
				"send_welcome_email": 0,
			}
		).insert(ignore_permissions=True)
		from frappe.utils.password import update_password

		update_password(non_cloudy, PASSWORD)
		frappe.db.commit()
		answers = []
		for address, password in (
			(active, "wrong-" + PASSWORD),
			(s.email("unknown"), PASSWORD),
			(disabled, PASSWORD),
			(non_cloudy, PASSWORD),
		):
			response = Client().post("/auth/login", {"email": address, "password": password})
			self.assertEqual(response.status_code, 401)
			answers.append(without_request_id(problem(response)))
		self.assertTrue(all(a == answers[0] for a in answers), answers)
		self.assertEqual(answers[0]["code"], "invalid_credentials")

	def test_lockout_after_repeated_failures_even_with_the_right_password(self):
		address = s.make_user()
		for _ in range(5):
			Client().post("/auth/login", {"email": address, "password": "wrong-password-1"})
		locked = Client().post("/auth/login", {"email": address, "password": PASSWORD})
		self.assertEqual(locked.status_code, 429)
		self.assertEqual(problem(locked)["code"], "too_many_attempts")
		self.assertGreater(int(locked.headers["Retry-After"]), 0)
		# Unknown addresses lock the same way (no enumeration through lockout behaviour).
		unknown = s.email("ghost")
		for _ in range(5):
			Client().post("/auth/login", {"email": unknown, "password": "wrong-password-1"})
		self.assertEqual(
			problem(Client().post("/auth/login", {"email": unknown, "password": "x"}))["code"],
			"too_many_attempts",
		)
		s.reset_limits()
		self.assertEqual(Client().login(address).status_code, 200)

	def test_per_address_rate_limit(self):
		for _ in range(30):
			Client().post("/auth/login", {"email": s.email("spray"), "password": "x"})
		response = Client().post("/auth/login", {"email": s.email("spray"), "password": "x"})
		self.assertEqual(response.status_code, 429)
		self.assertEqual(problem(response)["code"], "rate_limited")

	def test_validation_errors(self):
		response = Client().post("/auth/login", {"email": "a@b.c"})
		self.assertEqual(response.status_code, 400)
		self.assertEqual(problem(response)["errors"][0]["field"], "password")
		response = Client().post("/auth/login", {"email": "a@b.c", "password": "x", "extra": 1})
		self.assertEqual(problem(response)["errors"][0]["field"], "extra")
		response = Client().raw(
			"POST",
			"/api/cloudy/v1/auth/login",
			data="email=a",
			headers={"Content-Type": "application/x-www-form-urlencoded"},
		)
		self.assertEqual(response.status_code, 415)

	def test_logout_invalidates_the_cookie(self):
		client = self.signed_in(s.make_user())
		old_sid = client.sid
		self.assertEqual(client.post("/auth/logout").status_code, 204)
		replay = Client()
		replay.http.cookies.set("sid", old_sid)
		self.assertFalse(replay.get("/session").json()["authenticated"])
		self.assertEqual(problem(replay.get("/account"))["code"], "authentication_required")


class TestCsrfAndOrigin(Base):
	def test_unsafe_requests_need_the_session_csrf_token(self):
		client = self.signed_in(s.make_user())
		body = {"preferences": {"theme": "dark"}}
		missing = client.call("PATCH", "/account", body, csrf=False)
		self.assertEqual(missing.status_code, 403)
		self.assertEqual(problem(missing)["code"], "csrf_token_invalid")
		wrong = client.call(
			"PATCH",
			"/account",
			body,
			csrf=False,
			headers={"X-Frappe-CSRF-Token": "x" * 20},
		)
		self.assertEqual(problem(wrong)["code"], "csrf_token_invalid")
		self.assertEqual(client.call("PATCH", "/account", body).status_code, 200)

	def test_cross_origin_unsafe_requests_are_refused(self):
		client = self.signed_in(s.make_user())
		response = client.call(
			"PATCH",
			"/account",
			{"preferences": {"theme": "dark"}},
			headers={"Origin": "https://evil.example"},
		)
		self.assertEqual(response.status_code, 403)
		self.assertEqual(problem(response)["code"], "origin_not_allowed")


class TestSessionLifetime(Base):
	def _edit_session(self, client: Client, **changes):
		session_hash = hash_sid(client.sid)
		s.fresh()
		row = frappe.db.sql("select sessiondata from `tabSessions` where sid = %s", session_hash)
		data = json.loads(row[0][0])
		data.update({k: v for k, v in changes.items() if k != "lastupdate"})
		frappe.db.sql(
			"update `tabSessions` set sessiondata = %s where sid = %s",
			(json.dumps(data), session_hash),
		)
		if "lastupdate" in changes:
			frappe.db.sql(
				"update `tabSessions` set lastupdate = %s where sid = %s",
				(changes["lastupdate"], session_hash),
			)
		frappe.db.commit()
		frappe.cache.hdel("session", session_hash)

	def test_absolute_expiry(self):
		client = self.signed_in(s.make_user())
		self._edit_session(client, session_end="2000-01-01T00:00:00+00:00")
		response = client.get("/account")
		self.assertEqual(response.status_code, 401)
		self.assertEqual(problem(response)["reason"], "session_expired")
		self.assertFalse(client.get("/session").json()["authenticated"])

	def test_idle_expiry(self):
		client = self.signed_in(s.make_user())
		self._edit_session(client, lastupdate=now_datetime() - timedelta(days=400))
		self.assertFalse(client.get("/session").json()["authenticated"])
		self.assertEqual(client.get("/account").status_code, 401)


class TestDevices(Base):
	def test_revoked_device_loses_access_immediately(self):
		address = s.make_user()
		laptop, phone = self.signed_in(address), self.signed_in(address)
		phone_device = phone.get("/session").json()["session"]["device_id"]
		devices = laptop.get("/account/devices").json()["devices"]
		self.assertEqual(len(devices), 2)
		self.assertEqual(sum(d["current"] for d in devices), 1)
		self.assertEqual(laptop.call("DELETE", f"/account/devices/{phone_device}").status_code, 204)
		response = phone.get("/account")
		self.assertEqual(response.status_code, 401)
		self.assertIn(problem(response)["code"], ("session_ended", "authentication_required"))
		self.assertEqual(laptop.get("/account").status_code, 200)
		# Idempotent.
		self.assertEqual(laptop.call("DELETE", f"/account/devices/{phone_device}").status_code, 204)

	def test_revoked_device_with_surviving_session_record_is_cut_off(self):
		address = s.make_user()
		client = self.signed_in(address)
		device = client.get("/session").json()["session"]["device_id"]
		# Revoke the device record only; the Frappe session record stays in place.
		frappe.db.set_value("Cloudy Device", device, "status", "revoked")
		frappe.db.commit()
		response = client.get("/account")
		self.assertEqual(response.status_code, 401)
		self.assertEqual(problem(response)["reason"], "device_revoked")
		s.fresh()
		self.assertTrue(
			frappe.db.exists("Cloudy Audit Event", {"event": "session.ended", "subject": address})
		)

	def test_revoke_all_keeps_or_ends_the_current_session(self):
		address = s.make_user()
		a, b, c = (self.signed_in(address) for _ in range(3))
		result = a.post("/account/devices/revoke-all", {}).json()
		self.assertEqual(result["revoked"], 2)
		self.assertEqual(b.get("/account").status_code, 401)
		self.assertEqual(c.get("/account").status_code, 401)
		self.assertEqual(a.get("/account").status_code, 200)
		self.assertEqual(
			a.post("/account/devices/revoke-all", {"include_current": True}).status_code,
			200,
		)
		self.assertEqual(a.get("/account").status_code, 401)

	def test_users_cannot_touch_each_others_devices(self):
		alice, bob = (
			self.signed_in(s.make_user("alice")),
			self.signed_in(s.make_user("bob")),
		)
		bob_device = bob.get("/session").json()["session"]["device_id"]
		self.assertEqual(
			problem(alice.call("DELETE", f"/account/devices/{bob_device}"))["code"],
			"not_found",
		)
		self.assertEqual(bob.get("/account").status_code, 200)
		ids = {d["id"] for d in alice.get("/account/devices").json()["devices"]}
		self.assertNotIn(bob_device, ids)


class TestAccountsAndPermissions(Base):
	def test_regular_user_has_no_desk_and_no_generic_api(self):
		client = self.signed_in(s.make_user())
		for path in ("/desk", "/app", "/app/user"):
			response = client.raw("GET", path)
			self.assertEqual(
				(response.status_code, response.headers["Location"].rsplit("/", 1)[-1]),
				(302, ""),
				path,
			)
		for path in (
			"/api/method/frappe.auth.get_logged_user",
			"/api/resource/User",
			"/api/method/frappe.client.get_list?doctype=User",
		):
			self.assertEqual(client.raw("GET", path).status_code, 404, path)
		self.assertEqual(problem(client.get("/admin/users"))["code"], "forbidden")
		self.assertEqual(problem(client.get("/admin/audit-events"))["code"], "forbidden")
		self.assertEqual(
			frappe.db.get_value("User", client.get("/session").json()["user"]["email"], "user_type"),
			"Website User",
		)

	def test_cloudy_admin_has_admin_api_but_no_desk(self):
		admin = self.admin()
		self.assertEqual(admin.get("/admin/users").status_code, 200)
		self.assertEqual(admin.raw("GET", "/desk").status_code, 302)
		self.assertEqual(admin.raw("GET", "/api/resource/User").status_code, 404)

	def test_administrators_need_two_factor_for_admin_privileges(self):
		address = s.make_user("admin-no2fa", admin=True, two_factor=False)
		client = self.signed_in(address)
		self.assertEqual(problem(client.get("/admin/users"))["code"], "two_factor_required")
		self.assertEqual(client.get("/session").status_code, 200)  # ordinary use continues
		setup = client.post("/account/two-factor/setup", {"password": PASSWORD}).json()
		s.SECRETS_SEEN.add(setup["secret"])
		code = pyotp.TOTP(setup["secret"]).now()
		self.assertEqual(client.post("/account/two-factor/confirm", {"code": code}).status_code, 200)
		self.assertEqual(client.get("/admin/users").status_code, 200)

	def test_system_manager_reaches_desk_through_cloudy_sign_in(self):
		client = Client()
		self.assertEqual(client.login("Administrator", s.admin_password()).status_code, 200)
		self.assertEqual(client.raw("GET", "/desk").status_code, 200)
		client.post("/auth/logout")

	def test_app_access_is_enforced(self):
		admin = self.admin()
		address = s.make_user("lensonly", apps=("lens",))
		user = self.signed_in(address)
		self.assertEqual(user.get("/lens/status").status_code, 200)
		self.assertEqual(problem(user.get("/drive/status"))["code"], "app_access_denied")
		launcher = {a["id"]: a for a in user.get("/apps").json()["apps"]}
		self.assertEqual(
			(launcher["lens"], launcher["drive"]),
			(
				{"id": "lens", "name": "Lens", "path": "/lens", "enabled": True, "on": True},
				{"id": "drive", "name": "Drive", "path": "/drive", "enabled": False, "on": True},
			),
		)
		# Basket, Agenda, Tempo are listed (D-190) but not usable without their role, whatever their server switch.
		self.assertEqual({launcher[a]["enabled"] for a in NEW_APPS_OFF}, {False})
		account_id = user.get("/session").json()["user"]["id"]
		changed = admin.call(
			"PATCH",
			f"/admin/users/{account_id}",
			{"apps": {"lens": False, "drive": True}},
		)
		self.assertEqual(changed.status_code, 200, changed.text)
		self.assertEqual(changed.json()["apps"], {"lens": False, "drive": True, **NEW_APPS_OFF})
		self.assertEqual(user.get("/lens/status").status_code, 403)
		self.assertEqual(user.get("/drive/status").status_code, 200)

	def test_deactivation_ends_existing_sessions_and_blocks_sign_in(self):
		admin = self.admin()
		address = s.make_user()
		user = self.signed_in(address)
		account_id = user.get("/session").json()["user"]["id"]
		self.assertFalse(
			admin.call("PATCH", f"/admin/users/{account_id}", {"enabled": False}).json()["enabled"]
		)
		response = user.get("/account")
		self.assertEqual(response.status_code, 401)
		self.assertEqual(
			problem(Client().post("/auth/login", {"email": address, "password": PASSWORD}))["code"],
			"invalid_credentials",
		)
		admin.call("PATCH", f"/admin/users/{account_id}", {"enabled": True})
		self.assertEqual(Client().login(address).status_code, 200)

	def test_admin_sets_account_quota(self):
		admin = self.admin()
		address = s.make_user("quota", apps=("drive",))
		user = self.signed_in(address)
		account_id = user.get("/session").json()["user"]["id"]
		body = {"app": "drive", "filename": "q.bin", "size": 4096, "content_type": "application/octet-stream"}
		updated = admin.call("PATCH", f"/admin/users/{account_id}", {"quota_bytes": 1000})
		self.assertEqual(updated.status_code, 200)
		self.assertEqual(updated.json()["quota_bytes"], 1000)
		self.assertEqual(problem(user.post("/transfer/uploads", body))["code"], "quota_exceeded")
		self.assertEqual(user.get("/storage/usage").json()["quota_bytes"], 1000)
		self.assertEqual(
			problem(admin.call("PATCH", f"/admin/users/{account_id}", {"quota_bytes": -1}))["code"],
			"validation_error",
		)
		# 0 returns the account to the platform default (no quota on the development site).
		self.assertEqual(
			admin.call("PATCH", f"/admin/users/{account_id}", {"quota_bytes": 0}).status_code, 200
		)
		ticket = user.post("/transfer/uploads", body)
		self.assertEqual(ticket.status_code, 201)
		s.SECRETS_SEEN.add(ticket.json()["ticket"])
		self.assertEqual(
			user.call("DELETE", f"/transfer/uploads/{ticket.json()['upload_id']}").status_code, 204
		)
		events = admin.get(f"/admin/audit-events?event=account.quota_changed&subject={address}").json()[
			"events"
		]
		self.assertEqual([e["details"]["quota_bytes"] for e in events], [0, 1000])
		# Timestamps carry their offset, and the paging cursor accepts them back.
		self.assertRegex(events[0]["at"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(\.\d+)?[+-]\d\d:\d\d$")
		older = admin.get(
			f"/admin/audit-events?event=account.quota_changed&subject={address}&before={quote(events[0]['at'])}"
		).json()["events"]
		self.assertEqual([e["id"] for e in older], [events[1]["id"]])

	def test_admin_devices_transfers_and_maintenance(self):
		admin = self.admin()
		address = s.make_user("ops", apps=("drive",))
		laptop, phone = self.signed_in(address), self.signed_in(address)
		account_id = laptop.get("/session").json()["user"]["id"]
		phone_device = phone.get("/session").json()["session"]["device_id"]
		self.assertEqual(problem(laptop.get(f"/admin/users/{account_id}/devices"))["code"], "forbidden")
		devices = admin.get(f"/admin/users/{account_id}/devices").json()["devices"]
		self.assertEqual((len(devices), all(d["signed_in"] for d in devices)), (2, True))
		self.assertEqual(
			admin.post(f"/admin/users/{account_id}/devices/{phone_device}/revoke", {}).status_code, 204
		)
		self.assertEqual(phone.get("/account").status_code, 401)
		self.assertEqual(laptop.get("/account").status_code, 200)
		self.assertEqual(
			problem(
				admin.post(
					f"/admin/users/{account_id}/devices/00000000-0000-4000-8000-000000000000/revoke", {}
				)
			)["code"],
			"not_found",
		)

		# Transfers: an upload in progress is listed (without its name) and can be cancelled once.
		body = {
			"app": "drive",
			"filename": "secret-plan.bin",
			"size": 2048,
			"content_type": "application/octet-stream",
		}
		ticket = laptop.post("/transfer/uploads", body).json()
		s.SECRETS_SEEN.add(ticket["ticket"])
		listing = admin.get("/admin/transfers").json()
		row = next(r for r in listing["active"] if r["id"] == ticket["upload_id"])
		self.assertEqual((row["user"], row["size"], row["state"]), (address, 2048, "ticketed"))
		self.assertNotIn("secret-plan", json.dumps(listing))
		self.assertEqual(admin.post(f"/admin/transfers/{ticket['upload_id']}/cancel", {}).status_code, 204)
		self.assertEqual(
			problem(admin.post(f"/admin/transfers/{ticket['upload_id']}/cancel", {}))["code"],
			"upload_not_active",
		)
		failed = admin.get("/admin/transfers").json()["recent_failures"]
		self.assertIn(
			("cancelled", "cancelled_by_admin"),
			{(r["state"], r["failure_reason"]) for r in failed if r["id"] == ticket["upload_id"]},
		)

		# Maintenance: garbage collection pauses and resumes; stale uploads expire on demand.
		state = admin.post("/admin/maintenance/gc", {"action": "pause", "minutes": 30}).json()
		self.assertTrue(state["gc"]["paused_until"])
		self.assertIsNone(
			admin.post("/admin/maintenance/gc", {"action": "resume"}).json()["gc"]["paused_until"]
		)
		self.assertIsInstance(admin.post("/admin/maintenance/expire-uploads", {}).json()["expired"], int)
		self.assertTrue(admin.get("/admin/maintenance").json()["scheduler_enabled"] in (True, False))
		s.fresh()
		for event in (
			"device.revoked_by_admin",
			"storage.upload_cancelled_by_admin",
			"storage.gc_paused",
			"storage.gc_resumed",
		):
			self.assertTrue(frappe.db.exists("Cloudy Audit Event", {"event": event}), event)

	def test_admin_guards(self):
		admin = self.admin()
		me = admin.get("/session").json()["user"]["id"]
		self.assertEqual(
			problem(admin.call("PATCH", f"/admin/users/{me}", {"enabled": False}))["code"],
			"self_lockout",
		)
		self.assertEqual(
			problem(admin.call("PATCH", f"/admin/users/{me}", {"admin": False}))["code"],
			"self_lockout",
		)
		s.fresh()
		from cloudy_core.identity.accounts import get_account

		administrator = get_account("Administrator").name
		frappe.db.commit()
		self.assertEqual(
			problem(admin.call("PATCH", f"/admin/users/{administrator}", {"enabled": False}))["code"],
			"protected_account",
		)
		self.assertEqual(problem(admin.get("/admin/users/not-a-uuid"))["code"], "not_found")

	def test_profile_preferences(self):
		client = self.signed_in(s.make_user())
		updated = client.call(
			"PATCH",
			"/account",
			{
				"full_name": "New Name",
				"preferences": {
					"language": "en",
					"time_zone": "Europe/Paris",
					"theme": "dark",
					"start_app": "drive",
				},
			},
		)
		self.assertEqual(updated.status_code, 200, updated.text)
		body = updated.json()
		self.assertEqual(body["full_name"], "New Name")
		self.assertEqual(
			body["preferences"],
			{
				"language": "en",
				"time_zone": "Europe/Paris",
				"theme": "dark",
				"start_app": "drive",
				# Hover previews (Lens): on unless turned off.
				"hover_video": True,
				"hover_live": True,
			},
		)
		bad = client.call("PATCH", "/account", {"preferences": {"time_zone": "Mars/Base"}})
		self.assertEqual(problem(bad)["errors"][0]["field"], "preferences.time_zone")

	def test_password_change_signs_out_other_devices(self):
		address = s.make_user()
		a, b = self.signed_in(address), self.signed_in(address)
		wrong = a.post(
			"/account/password",
			{"current_password": "nope", "new_password": s.NEW_PASSWORD},
		)
		self.assertEqual(problem(wrong)["code"], "wrong_password")
		weak = a.post(
			"/account/password",
			{"current_password": PASSWORD, "new_password": "password1"},
		)
		self.assertEqual(problem(weak)["code"], "weak_password")
		self.assertEqual(
			a.post(
				"/account/password",
				{"current_password": PASSWORD, "new_password": s.NEW_PASSWORD},
			).status_code,
			200,
		)
		self.assertEqual(a.get("/account").status_code, 200)
		self.assertEqual(b.get("/account").status_code, 401)
		self.assertEqual(Client().login(address, s.NEW_PASSWORD).status_code, 200)


class TestTwoFactor(Base):
	def enroll(self, client: Client) -> pyotp.TOTP:
		setup = client.post("/account/two-factor/setup", {"password": PASSWORD})
		self.assertEqual(setup.status_code, 200, setup.text)
		secret = setup.json()["secret"]
		s.SECRETS_SEEN.add(secret)
		totp = pyotp.TOTP(secret)
		self.assertEqual(
			problem(client.post("/account/two-factor/confirm", {"code": "000000"}))["code"],
			"invalid_code",
		)
		self.assertEqual(
			client.post("/account/two-factor/confirm", {"code": totp.now()}).json(),
			{"enabled": True},
		)
		return totp

	def test_enrollment_and_sign_in_with_second_factor(self):
		address = s.make_user()
		client = self.signed_in(address)
		totp = self.enroll(client)
		first = Client().post("/auth/login", {"email": address, "password": PASSWORD})
		self.assertEqual(first.status_code, 202)
		self.assertEqual(first.json()["status"], "two_factor_required")
		self.assertNotIn("sid", {c.name for c in Client().http.cookies})
		challenge = first.json()["challenge"]
		s.SECRETS_SEEN.add(challenge)
		bad = Client().post("/auth/login/two-factor", {"challenge": challenge, "code": "123456"})
		self.assertEqual(problem(bad)["code"], "invalid_code")
		code = totp.at(time.time() + 30)
		ok = Client().post("/auth/login/two-factor", {"challenge": challenge, "code": code})
		self.assertEqual(ok.status_code, 200)
		# The challenge and the code are single-use.
		self.assertEqual(
			problem(Client().post("/auth/login/two-factor", {"challenge": challenge, "code": code}))["code"],
			"challenge_expired",
		)
		again = Client().post("/auth/login", {"email": address, "password": PASSWORD}).json()["challenge"]
		self.assertEqual(
			problem(Client().post("/auth/login/two-factor", {"challenge": again, "code": code}))["code"],
			"invalid_code",
		)

	def test_challenge_dies_after_five_wrong_codes(self):
		address = s.make_user()
		self.enroll(self.signed_in(address))
		challenge = Client().post("/auth/login", {"email": address, "password": PASSWORD}).json()["challenge"]
		for _ in range(5):
			Client().post("/auth/login/two-factor", {"challenge": challenge, "code": "111111"})
		s.reset_limits()
		final = Client().post("/auth/login/two-factor", {"challenge": challenge, "code": "111111"})
		self.assertEqual(problem(final)["code"], "challenge_expired")

	def test_emergency_route_also_requires_the_second_factor(self):
		# The emergency page uses the same endpoints; a password alone never yields a session.
		address = s.make_user("admin2fa", admin=True, two_factor=False)
		self.enroll(self.signed_in(address))
		client = Client()
		response = client.post(
			"/auth/login",
			{
				"email": address,
				"password": PASSWORD,
				"device": {"name": "Emergency administration"},
			},
		)
		self.assertEqual(response.status_code, 202)
		self.assertIn(client.sid, (None, "Guest"))
		self.assertEqual(client.raw("GET", "/desk").status_code, 302)

	def test_disable_and_admin_reset(self):
		address = s.make_user()
		client = self.signed_in(address)
		totp = self.enroll(client)
		self.assertEqual(
			problem(
				client.post(
					"/account/two-factor/disable",
					{"password": PASSWORD, "code": "000000"},
				)
			)["code"],
			"invalid_code",
		)
		self.assertEqual(
			client.post(
				"/account/two-factor/disable",
				{"password": PASSWORD, "code": totp.at(time.time() + 30)},
			).json(),
			{"enabled": False},
		)
		self.assertEqual(Client().login(address).status_code, 200)
		totp = self.enroll(client)
		admin = self.admin()
		account_id = client.get("/session").json()["user"]["id"]
		self.assertEqual(
			admin.call("DELETE", f"/admin/users/{account_id}/two-factor").status_code,
			204,
		)
		self.assertEqual(client.get("/account").status_code, 401)
		self.assertEqual(Client().login(address).status_code, 200)


class TestInvitations(Base):
	def invite(self, admin: Client, address: str, **extra):
		response = admin.post("/admin/invitations", {"email": address, **extra})
		self.assertEqual(response.status_code, 201, response.text)
		return response.json()

	def test_invitation_lifecycle(self):
		admin = self.admin()
		address = s.email("invitee")
		created = self.invite(admin, address, apps={"lens": True, "drive": False})
		token = created["accept_url"].split("#token=")[1]
		s.SECRETS_SEEN.add(token)
		self.assertTrue(created["delivered"])
		mail = s.captured(address)
		self.assertEqual(s.link_token(mail[0]), token)
		check = Client().post("/auth/invitations/check", {"token": token}).json()
		self.assertEqual(
			(check["email"], check["apps"]), (address, {"lens": True, "drive": False, **NEW_APPS_OFF})
		)
		weak = Client().post(
			"/auth/invitations/accept",
			{"token": token, "full_name": "Invitee", "password": "short"},
		)
		self.assertEqual(problem(weak)["code"], "weak_password")
		accepted = Client().post(
			"/auth/invitations/accept",
			{"token": token, "full_name": "Invitee", "password": PASSWORD},
		)
		self.assertEqual(accepted.status_code, 201, accepted.text)
		user = self.signed_in(address)
		self.assertEqual(user.get("/session").json()["apps"], {"lens": True, "drive": False, **NEW_APPS_OFF})
		again = Client().post(
			"/auth/invitations/accept",
			{"token": token, "full_name": "Again", "password": PASSWORD},
		)
		self.assertEqual((again.status_code, problem(again)["code"]), (410, "link_invalid"))
		self.assertEqual(
			problem(admin.post("/admin/invitations", {"email": address}))["code"],
			"account_exists",
		)

	def test_revoked_replaced_expired_and_invalid_links(self):
		admin = self.admin()
		address = s.email("invitee")
		first = self.invite(admin, address)["accept_url"].split("#token=")[1]
		second = self.invite(admin, address)
		token = second["accept_url"].split("#token=")[1]
		self.assertEqual(Client().post("/auth/invitations/check", {"token": first}).status_code, 410)
		self.assertEqual(
			admin.call("DELETE", f"/admin/invitations/{second['invitation']['id']}").status_code,
			204,
		)
		self.assertEqual(
			admin.call("DELETE", f"/admin/invitations/{second['invitation']['id']}").status_code,
			204,
		)
		self.assertEqual(Client().post("/auth/invitations/check", {"token": token}).status_code, 410)
		third = self.invite(admin, address)
		frappe.db.set_value(
			"Cloudy Invitation",
			third["invitation"]["id"],
			"expires_at",
			now_datetime() - timedelta(minutes=1),
		)
		frappe.db.commit()
		expired = Client().post(
			"/auth/invitations/accept",
			{
				"token": third["accept_url"].split("#token=")[1],
				"full_name": "X",
				"password": PASSWORD,
			},
		)
		self.assertEqual(problem(expired)["code"], "link_invalid")
		listed = admin.get("/admin/invitations?status=expired").json()["invitations"]
		self.assertIn(third["invitation"]["id"], [i["id"] for i in listed])
		self.assertEqual(
			Client().post("/auth/invitations/check", {"token": "A" * 43}).status_code,
			410,
		)
		self.assertEqual(
			Client().post("/auth/invitations/check", {"token": "short"}).status_code,
			400,
		)

	def test_concurrent_acceptance_creates_one_account(self):
		admin = self.admin()
		address = s.email("race")
		token = self.invite(admin, address)["accept_url"].split("#token=")[1]
		results: list[int] = []

		def accept():
			response = Client().post(
				"/auth/invitations/accept",
				{"token": token, "full_name": "Racer", "password": PASSWORD},
			)
			results.append(response.status_code)

		threads = [threading.Thread(target=accept) for _ in range(6)]
		for thread in threads:
			thread.start()
		for thread in threads:
			thread.join()
		self.assertEqual(results.count(201), 1, results)
		self.assertTrue(all(code in (201, 409, 410) for code in results), results)
		s.fresh()
		self.assertEqual(frappe.db.count("User", {"name": address}), 1)
		self.assertEqual(frappe.db.count("Cloudy Account", {"user": address}), 1)

	def test_admin_only_policy_disables_invitations(self):
		admin = self.admin()
		address = s.email("policy")
		token = self.invite(admin, address)["accept_url"].split("#token=")[1]
		try:
			self.assertEqual(
				admin.call("PATCH", "/admin/settings", {"registration_policy": "admin"}).status_code,
				200,
			)
			self.assertEqual(
				problem(admin.post("/admin/invitations", {"email": s.email("x")}))["code"],
				"invitations_disabled",
			)
			self.assertEqual(
				problem(
					Client().post(
						"/auth/invitations/accept",
						{"token": token, "full_name": "P", "password": PASSWORD},
					)
				)["code"],
				"registration_closed",
			)
		finally:
			admin.call("PATCH", "/admin/settings", {"registration_policy": "invitation"})

	def test_admin_created_account_activation(self):
		admin = self.admin()
		address = s.email("created")
		created = admin.post(
			"/admin/users",
			{"email": address, "full_name": "Created Person", "apps": {"drive": False}},
		)
		self.assertEqual(created.status_code, 201, created.text)
		self.assertEqual(created.json()["user"]["apps"], {"lens": True, "drive": False, **NEW_APPS_OFF})
		token = created.json()["activation_url"].split("#token=")[1]
		s.SECRETS_SEEN.add(token)
		self.assertEqual(
			problem(Client().post("/auth/login", {"email": address, "password": PASSWORD}))["code"],
			"invalid_credentials",
		)
		self.assertEqual(
			Client().post("/auth/activation/complete", {"token": token, "password": PASSWORD}).status_code,
			200,
		)
		self.assertEqual(Client().login(address).status_code, 200)
		self.assertEqual(
			Client().post("/auth/activation/complete", {"token": token, "password": PASSWORD}).status_code,
			410,
		)
		self.assertEqual(
			problem(admin.post("/admin/users", {"email": address, "full_name": "Dup"}))["code"],
			"account_exists",
		)


class TestRegistration(Base):
	def test_closed_by_default(self):
		response = Client().post("/auth/register", {"email": s.email("reg"), "full_name": "Reg"})
		self.assertEqual(problem(response)["code"], "registration_closed")

	def test_open_registration_with_email_verification(self):
		s.set_settings(registration_policy="open")
		try:
			address = s.email("reg")
			existing = s.make_user()
			new = Client().post("/auth/register", {"email": address, "full_name": "Reg Person"})
			dup = Client().post("/auth/register", {"email": existing, "full_name": "Someone"})
			self.assertEqual((new.status_code, new.json()), (dup.status_code, dup.json()))
			self.assertEqual(s.captured(existing)[0]["template"], "account_exists")
			token = s.link_token(s.captured(address)[0])
			self.assertEqual(
				Client().post("/auth/register/check", {"token": token}).json()["email"],
				address,
			)
			# No account exists before verification; nothing can be pre-registered.
			s.fresh()
			self.assertFalse(frappe.db.exists("User", address))
			weak = Client().post("/auth/register/complete", {"token": token, "password": "aaaaaaaaaaaa"})
			self.assertEqual(problem(weak)["code"], "weak_password")
			done = Client().post("/auth/register/complete", {"token": token, "password": PASSWORD})
			self.assertEqual(done.status_code, 201, done.text)
			self.assertEqual(
				Client().post("/auth/register/complete", {"token": token, "password": PASSWORD}).status_code,
				410,
			)
			client = self.signed_in(address)
			self.assertEqual(
				client.get("/session").json()["apps"], {"lens": True, "drive": True, **NEW_APPS_OFF}
			)
		finally:
			s.set_settings(registration_policy="invitation")

	def test_repeated_requests_are_rate_limited_silently(self):
		s.set_settings(registration_policy="open")
		try:
			address = s.email("repeat")
			for _ in range(5):
				self.assertEqual(
					Client().post("/auth/register", {"email": address, "full_name": "R"}).status_code,
					202,
				)
			self.assertEqual(len(s.captured(address)), 3)
		finally:
			s.set_settings(registration_policy="invitation")


class TestRecovery(Base):
	def request_reset(self, address) -> str:
		self.assertEqual(Client().post("/auth/recovery", {"email": address}).status_code, 202)
		return s.link_token(s.captured(address)[0])

	def test_same_answer_for_known_and_unknown_addresses(self):
		known, unknown = s.make_user(), s.email("nobody")
		a = Client().post("/auth/recovery", {"email": known})
		b = Client().post("/auth/recovery", {"email": unknown})
		self.assertEqual((a.status_code, a.json()), (b.status_code, b.json()))
		self.assertEqual(len(s.captured(known)), 1)
		self.assertEqual(s.captured(unknown, wait=0), [])

	def test_reset_signs_out_everywhere_and_is_single_use(self):
		address = s.make_user()
		session = self.signed_in(address)
		token = self.request_reset(address)
		self.assertEqual(
			Client().post("/auth/recovery/check", {"token": token}).json()["email"],
			address,
		)
		done = Client().post("/auth/recovery/complete", {"token": token, "password": s.NEW_PASSWORD})
		self.assertEqual(done.status_code, 200, done.text)
		self.assertEqual(session.get("/account").status_code, 401)
		self.assertEqual(
			Client().post("/auth/login", {"email": address, "password": PASSWORD}).status_code,
			401,
		)
		self.assertEqual(Client().login(address, s.NEW_PASSWORD).status_code, 200)
		reused = Client().post("/auth/recovery/complete", {"token": token, "password": PASSWORD})
		self.assertEqual((reused.status_code, problem(reused)["code"]), (410, "link_invalid"))
		s.fresh()
		self.assertTrue(
			frappe.db.exists(
				"Cloudy Audit Event",
				{"event": "recovery.completed", "subject": address},
			)
		)

	def test_expired_superseded_and_invalid_tokens(self):
		address = s.make_user()
		first = self.request_reset(address)
		second = self.request_reset(address)
		self.assertEqual(Client().post("/auth/recovery/check", {"token": first}).status_code, 410)
		frappe.db.set_value(
			"Cloudy Token",
			{"token_hash": __import__("hashlib").sha256(second.encode()).hexdigest()},
			"expires_at",
			now_datetime() - timedelta(seconds=1),
		)
		frappe.db.commit()
		self.assertEqual(
			Client()
			.post("/auth/recovery/complete", {"token": second, "password": s.NEW_PASSWORD})
			.status_code,
			410,
		)
		self.assertEqual(
			Client()
			.post(
				"/auth/recovery/complete",
				{"token": "B" * 43, "password": s.NEW_PASSWORD},
			)
			.status_code,
			410,
		)
		self.assertEqual(
			Client().post("/auth/recovery/complete", {"token": "../../etc", "password": "x"}).status_code,
			400,
		)

	def test_weak_password_keeps_the_link_usable(self):
		address = s.make_user()
		token = self.request_reset(address)
		self.assertEqual(
			problem(Client().post("/auth/recovery/complete", {"token": token, "password": "123"}))["code"],
			"weak_password",
		)
		self.assertEqual(
			Client()
			.post("/auth/recovery/complete", {"token": token, "password": s.NEW_PASSWORD})
			.status_code,
			200,
		)

	def test_concurrent_use_of_one_link(self):
		address = s.make_user()
		token = self.request_reset(address)
		results: list[int] = []

		def complete():
			results.append(
				Client()
				.post(
					"/auth/recovery/complete",
					{"token": token, "password": s.NEW_PASSWORD},
				)
				.status_code
			)

		threads = [threading.Thread(target=complete) for _ in range(6)]
		for thread in threads:
			thread.start()
		for thread in threads:
			thread.join()
		self.assertEqual(sorted(results), [200] + [410] * 5)

	def test_recovery_rate_limits(self):
		address = s.make_user()
		for _ in range(5):
			self.assertEqual(Client().post("/auth/recovery", {"email": address}).status_code, 202)
		self.assertEqual(len(s.captured(address)), 3)
		for _ in range(5):
			Client().post("/auth/recovery", {"email": s.email("x")})
		limited = Client().post("/auth/recovery", {"email": address})
		self.assertEqual(problem(limited)["code"], "rate_limited")

	def test_disabled_accounts_get_no_reset_link(self):
		address = s.make_user()
		frappe.db.set_value("User", address, "enabled", 0)
		frappe.db.commit()
		self.assertEqual(Client().post("/auth/recovery", {"email": address}).status_code, 202)
		self.assertEqual(s.captured(address, wait=0), [])

	def test_reset_links_ignore_the_request_host(self):
		address = s.make_user()
		Client().raw(
			"POST",
			"/api/cloudy/v1/auth/recovery",
			json={"email": address},
			headers={"Host": "evil.example"},
		)
		body = s.captured(address)[0]["body"]
		self.assertIn(frappe.conf.cloudy_public_url + "/reset#token=", body)
		self.assertNotIn("evil.example", body)


class TestNativeAppOAuth(Base):
	"""A native app as an automated client: PKCE sign-in, bearer API calls, refresh rotation,
	revocation and the ways an app's access ends."""

	REDIRECT = "http://127.0.0.1:53682/oauth/callback"  # loopback, any port (RFC 8252)

	def grant(self, web: Client, device_name="Test iPhone"):
		import base64
		import hashlib
		import secrets
		from urllib.parse import parse_qs, urlsplit

		verifier = secrets.token_urlsafe(48)
		challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
		q = f"client_id=cloudy-apple&redirect_uri={quote(self.REDIRECT)}&code_challenge={challenge}&code_challenge_method=S256&state=xyz"
		self.assertEqual(web.get(f"/oauth/authorize?{q}").json()["client_id"], "cloudy-apple")
		# Apps send OpenID ui_locales when discovery lists it; the consent check accepts it.
		self.assertEqual(web.get(f"/oauth/authorize?{q}&ui_locales=fr").json()["client_id"], "cloudy-apple")
		approved = web.post(
			"/oauth/authorize",
			{
				"client_id": "cloudy-apple",
				"redirect_uri": self.REDIRECT,
				"code_challenge": challenge,
				"code_challenge_method": "S256",
				"state": "xyz",
				"device_name": device_name,
			},
		).json()
		back = urlsplit(approved["redirect_to"])
		params = parse_qs(back.query)
		self.assertEqual((back.netloc, params["state"]), ("127.0.0.1:53682", ["xyz"]))
		s.SECRETS_SEEN.add(params["code"][0])
		return params["code"][0], verifier

	def token(self, **form):
		r = requests.post(s.EDGE + "/api/cloudy/v1/oauth/token", data=form, timeout=30)
		if r.ok:
			for k in ("access_token", "refresh_token"):
				s.SECRETS_SEEN.add(r.json()[k])
		return r

	def bearer(self, token, path, method="GET", body=None):
		return requests.request(
			method,
			s.EDGE + "/api/cloudy/v1" + path,
			json=body,
			headers={"Authorization": f"Bearer {token}"},
			timeout=30,
		)

	def test_app_signs_out_other_devices_and_stays_signed_in(self):
		address = s.make_user("app-others")
		web = self.signed_in(address)
		tokens = self.token(
			grant_type="authorization_code",
			client_id="cloudy-apple",
			**dict(zip(("code", "code_verifier"), self.grant(web), strict=True)),
			redirect_uri=self.REDIRECT,
		).json()
		r = self.bearer(
			tokens["access_token"], "/account/devices/revoke-all", "POST", {"include_current": False}
		)
		self.assertEqual(r.status_code, 200, r.text)
		self.assertEqual(r.json(), {"revoked": 1, "current_session_kept": True})
		# The app keeps its device, its access token and its refresh token; the browser is signed out.
		self.assertEqual(self.bearer(tokens["access_token"], "/account").status_code, 200)
		devices = self.bearer(tokens["access_token"], "/account/devices").json()["devices"]
		self.assertEqual([d["id"] for d in devices if d["status"] == "active"], [tokens["device_id"]])
		rotated = self.token(
			grant_type="refresh_token", client_id="cloudy-apple", refresh_token=tokens["refresh_token"]
		)
		self.assertEqual(rotated.status_code, 200, rotated.text)
		self.assertEqual(self.bearer(rotated.json()["access_token"], "/account").status_code, 200)
		self.assertEqual(web.get("/account").status_code, 401)

	def test_pkce_bearer_refresh_and_revocation(self):
		address = s.make_user("app")
		web = self.signed_in(address)
		discovery = requests.get(s.EDGE + "/.well-known/cloudy", timeout=30).json()["auth"]["oauth"]
		self.assertEqual((discovery["enabled"], discovery["code_challenge_methods"]), (True, ["S256"]))
		code, verifier = self.grant(web)
		# Wrong verifier, wrong redirect: refused; the code still works once, then never again.
		self.assertEqual(
			self.token(
				grant_type="authorization_code",
				client_id="cloudy-apple",
				code=code,
				redirect_uri=self.REDIRECT,
				code_verifier="x" * 50,
			).json()["error"],
			"invalid_grant",
		)
		self.assertEqual(
			self.token(
				grant_type="authorization_code",
				client_id="cloudy-apple",
				code=code,
				redirect_uri="http://127.0.0.1:1/other",
				code_verifier=verifier,
			).json()["error"],
			"invalid_grant",
		)
		r = self.token(
			grant_type="authorization_code",
			client_id="cloudy-apple",
			code=code,
			redirect_uri=self.REDIRECT,
			code_verifier=verifier,
		)
		self.assertEqual(r.status_code, 200, r.text)
		self.assertIn("no-store", r.headers.get("Cache-Control", ""))
		tokens = r.json()
		self.assertEqual(tokens["token_type"], "Bearer")
		# The app uses the API as the person, from its own device.
		me = self.bearer(tokens["access_token"], "/session").json()
		self.assertEqual((me["user"]["email"], me["session"]["device_id"]), (address, tokens["device_id"]))
		self.assertEqual(self.bearer(tokens["access_token"], "/storage/usage").status_code, 200)
		# Files as the app: a Drive upload through tus, a download through transfer bound to the app.
		from test_transfer import TUS, UPLOADS

		root = self.bearer(tokens["access_token"], "/drive/root").json()["id"]
		ticket = self.bearer(
			tokens["access_token"],
			"/drive/uploads",
			"POST",
			{"parent_id": root, "name": "from-app.txt", "size": 11, "content_type": "text/plain"},
		).json()
		s.SECRETS_SEEN.add(ticket["ticket"])
		created = requests.post(
			UPLOADS,
			headers={**TUS, "Upload-Length": "11", "Cloudy-Upload-Ticket": ticket["ticket"]},
			timeout=30,
		)
		s.SECRETS_SEEN.add(created.headers["Cloudy-Upload-Token"])
		done = requests.patch(
			UPLOADS + ticket["upload_id"],
			data=b"hello, app!",
			headers={
				**TUS,
				"Cloudy-Upload-Token": created.headers["Cloudy-Upload-Token"],
				"Content-Type": "application/offset+octet-stream",
				"Upload-Offset": "0",
			},
			timeout=30,
		)
		self.assertEqual(done.status_code, 201, done.text)
		node = self.bearer(tokens["access_token"], f"/drive/uploads/{ticket['upload_id']}").json()["node"]
		url = self.bearer(tokens["access_token"], f"/drive/nodes/{node['id']}/download", "POST", {}).json()[
			"url"
		]
		s.SECRETS_SEEN.add(url.rsplit("/", 1)[-1])
		self.assertEqual(requests.get(s.EDGE + url, timeout=30).content, b"hello, app!")
		devices = {d["id"]: d for d in web.get("/account/devices").json()["devices"]}
		self.assertTrue(devices[tokens["device_id"]]["signed_in"])
		self.assertEqual(devices[tokens["device_id"]]["name"], "Test iPhone")
		# A companion family for the app's Files extension: its own rotation, beside the app's, same device.
		self.assertEqual(web.post("/oauth/companion", {}).status_code, 403, "browser sessions get none")
		companion = self.bearer(tokens["access_token"], "/oauth/companion", "POST", {}).json()
		s.SECRETS_SEEN.update((companion["access_token"], companion["refresh_token"]))  # never in any log
		self.assertEqual(companion["device_id"], tokens["device_id"])
		self.assertEqual(
			self.bearer(companion["access_token"], "/oauth/companion", "POST", {}).status_code,
			403,
			"app only",
		)
		self.assertEqual(self.bearer(tokens["access_token"], "/account").status_code, 200, "the app is kept")
		self.assertNotEqual(companion["refresh_token"], tokens["refresh_token"])
		self.assertEqual(self.bearer(companion["access_token"], "/drive/root").status_code, 200)
		companion = self.token(
			grant_type="refresh_token", client_id="cloudy-apple", refresh_token=companion["refresh_token"]
		).json()
		self.assertEqual(self.bearer(companion["access_token"], "/drive/root").status_code, 200)
		# Its download links open: bound to its own live family of the same device.
		url = self.bearer(
			companion["access_token"], f"/drive/nodes/{node['id']}/download", "POST", {}
		).json()["url"]
		s.SECRETS_SEEN.add(url.rsplit("/", 1)[-1])
		self.assertEqual(requests.get(s.EDGE + url, timeout=30).content, b"hello, app!")
		again = self.bearer(tokens["access_token"], "/oauth/companion", "POST", {}).json()
		s.SECRETS_SEEN.update((again["access_token"], again["refresh_token"]))
		self.assertEqual(
			self.bearer(companion["access_token"], "/drive/root").status_code, 401, "a new grant replaces it"
		)
		self.assertEqual(self.bearer(again["access_token"], "/drive/root").status_code, 200)
		self.assertEqual(self.bearer(tokens["access_token"], "/account").status_code, 200, "the app stays")
		# The share extension has its own family beside the Files one: neither replaces the other.
		share = self.bearer(tokens["access_token"], "/oauth/companion", "POST", {"purpose": "share"}).json()
		s.SECRETS_SEEN.update((share["access_token"], share["refresh_token"]))
		self.assertEqual(self.bearer(again["access_token"], "/drive/root").status_code, 200, "Files kept")
		share = self.token(
			grant_type="refresh_token", client_id="cloudy-apple", refresh_token=share["refresh_token"]
		).json()
		s.SECRETS_SEEN.update((share["access_token"], share["refresh_token"]))
		renewed = self.bearer(tokens["access_token"], "/oauth/companion", "POST", {"purpose": "share"}).json()
		s.SECRETS_SEEN.update((renewed["access_token"], renewed["refresh_token"]))
		self.assertEqual(
			self.bearer(share["access_token"], "/drive/root").status_code,
			401,
			"a refreshed share family stays share",
		)
		self.assertEqual(
			self.bearer(again["access_token"], "/drive/root").status_code, 200, "Files still kept"
		)
		self.assertEqual(
			self.bearer(tokens["access_token"], "/oauth/companion", "POST", {"purpose": "other"}).status_code,
			400,
		)
		# Rotation: a refresh token works once; replaying it signs the device out.
		rotated = self.token(
			grant_type="refresh_token", client_id="cloudy-apple", refresh_token=tokens["refresh_token"]
		).json()
		self.assertNotEqual(rotated["access_token"], tokens["access_token"])
		self.assertEqual(self.bearer(rotated["access_token"], "/account").status_code, 200)
		replay = self.token(
			grant_type="refresh_token", client_id="cloudy-apple", refresh_token=tokens["refresh_token"]
		)
		self.assertEqual(replay.json()["error"], "invalid_grant")
		self.assertEqual(self.bearer(rotated["access_token"], "/account").status_code, 401)
		self.assertEqual(
			self.bearer(again["access_token"], "/drive/root").status_code, 401, "and its extension"
		)
		self.assertEqual(
			self.bearer(renewed["access_token"], "/drive/root").status_code, 401, "and the share one"
		)
		time.sleep(6)  # transfer caches an authorisation for 5 s
		self.assertEqual(requests.get(s.EDGE + url, timeout=30).status_code, 403, "links end with the app")
		self.assertEqual(
			self.token(
				grant_type="refresh_token", client_id="cloudy-apple", refresh_token=rotated["refresh_token"]
			).json()["error"],
			"invalid_grant",
		)
		# Code reuse is refused.
		self.assertEqual(
			self.token(
				grant_type="authorization_code",
				client_id="cloudy-apple",
				code=code,
				redirect_uri=self.REDIRECT,
				code_verifier=verifier,
			).json()["error"],
			"invalid_grant",
		)

		# Revocation endpoint (RFC 7009) and device sign-out from the web.
		second = self.token(
			grant_type="authorization_code",
			client_id="cloudy-apple",
			**dict(zip(("code", "code_verifier"), self.grant(web), strict=True)),
			redirect_uri=self.REDIRECT,
		).json()
		self.assertEqual(
			requests.post(
				s.EDGE + "/api/cloudy/v1/oauth/revoke", data={"token": second["refresh_token"]}, timeout=30
			).status_code,
			200,
		)
		self.assertEqual(self.bearer(second["access_token"], "/account").status_code, 401)
		third = self.token(
			grant_type="authorization_code",
			client_id="cloudy-apple",
			**dict(zip(("code", "code_verifier"), self.grant(web), strict=True)),
			redirect_uri=self.REDIRECT,
		).json()
		self.assertEqual(web.call("DELETE", f"/account/devices/{third['device_id']}").status_code, 204)
		self.assertEqual(self.bearer(third["access_token"], "/account").status_code, 401)
		self.assertEqual(
			self.token(
				grant_type="refresh_token", client_id="cloudy-apple", refresh_token=third["refresh_token"]
			).json()["error"],
			"invalid_grant",
		)

		# A password change ends every app, like every other device.
		fourth = self.token(
			grant_type="authorization_code",
			client_id="cloudy-apple",
			**dict(zip(("code", "code_verifier"), self.grant(web), strict=True)),
			redirect_uri=self.REDIRECT,
		).json()
		self.assertEqual(self.bearer(fourth["access_token"], "/account").status_code, 200)
		self.assertEqual(
			web.post(
				"/account/password", {"current_password": PASSWORD, "new_password": s.NEW_PASSWORD}
			).status_code,
			200,
		)
		self.assertEqual(self.bearer(fourth["access_token"], "/account").status_code, 401)
		self.assertEqual(
			self.token(
				grant_type="refresh_token", client_id="cloudy-apple", refresh_token=fourth["refresh_token"]
			).json()["error"],
			"invalid_grant",
		)

	def test_requests_are_checked(self):
		web = self.signed_in(s.make_user("app2"))
		bad = web.get(
			"/oauth/authorize?client_id=nope&redirect_uri=x&code_challenge="
			+ "a" * 43
			+ "&code_challenge_method=S256"
		)
		self.assertEqual((bad.status_code, bad.json()["error"]), (400, "invalid_client"))
		evil = web.get(
			"/oauth/authorize?client_id=cloudy-apple&redirect_uri="
			+ quote("https://evil.example/cb")
			+ "&code_challenge="
			+ "a" * 43
			+ "&code_challenge_method=S256"
		)
		self.assertEqual(evil.json()["error"], "invalid_request")
		plain = web.get(
			"/oauth/authorize?client_id=cloudy-apple&redirect_uri="
			+ quote(self.REDIRECT)
			+ "&code_challenge="
			+ "a" * 43
			+ "&code_challenge_method=plain"
		)
		self.assertEqual(plain.json()["error"], "invalid_request")
		self.assertEqual(web.get("/account").status_code, 200, "consent errors do not end the web session")
		self.assertEqual(
			problem(
				Client().post(
					"/oauth/authorize",
					{"client_id": "cloudy-apple", "redirect_uri": self.REDIRECT, "code_challenge": "a" * 43},
				)
			)["code"],
			"authentication_required",
		)
		# Only Cloudy access tokens are accepted, and only valid ones.
		self.assertEqual(self.bearer("cat_" + "x" * 40, "/account").status_code, 401)
		self.assertEqual(
			requests.get(
				s.EDGE + "/api/cloudy/v1/account", headers={"Authorization": "Basic dXNlcjpwYXNz"}, timeout=30
			).status_code,
			401,
		)
		self.assertEqual(
			requests.get(
				s.EDGE + "/api/cloudy/v1/account", headers={"Authorization": "token abc:def"}, timeout=30
			).status_code,
			401,
		)
		self.assertEqual(
			self.token(grant_type="password", client_id="cloudy-apple").json()["error"],
			"unsupported_grant_type",
		)


class TestSettingsAndAudit(Base):
	def test_settings_validation_and_storage_status(self):
		admin = self.admin()
		settings = admin.get("/admin/settings").json()
		# Reported by cloudy-transfer after verifying the external SSD (filesystem identity, areas).
		self.assertEqual((settings["storage"]["ready"], settings["storage"]["writable"]), (True, True))
		volume = admin.get("/admin/storage").json()["volume"]
		self.assertGreater(volume["free_bytes"], volume["floor_bytes"])
		self.assertEqual(
			problem(admin.call("PATCH", "/admin/settings", {"session_idle_hours": 0}))["code"],
			"validation_error",
		)
		self.assertEqual(
			problem(admin.call("PATCH", "/admin/settings", {"storage": {"root": "/"}}))["code"],
			"validation_error",
		)
		self.assertEqual(
			problem(admin.call("PATCH", "/admin/settings", {"storage": {"root": "/mnt/../etc"}}))["code"],
			"validation_error",
		)
		self.assertEqual(
			problem(admin.call("PATCH", "/admin/settings", {"surprise": 1}))["code"],
			"validation_error",
		)
		original = settings["server_name"]
		changed = admin.call("PATCH", "/admin/settings", {"server_name": "Cloudy Test"})
		self.assertEqual(changed.json()["server_name"], "Cloudy Test")
		admin.call("PATCH", "/admin/settings", {"server_name": original})
		events = admin.get("/admin/audit-events?event=admin.settings_changed&limit=5").json()["events"]
		self.assertIn("server_name", events[0]["details"]["fields"])

	def test_audit_trail_is_admin_only_and_records_security_events(self):
		address = s.make_user()
		Client().post("/auth/login", {"email": address, "password": "wrong-one-1"})
		user = self.signed_in(address)
		self.assertEqual(user.get("/admin/audit-events").status_code, 403)
		admin = self.admin()
		events = admin.get(f"/admin/audit-events?subject={address}&limit=50").json()["events"]
		kinds = {(e["event"], e["outcome"]) for e in events}
		self.assertIn(("auth.login", "failure"), kinds)
		self.assertIn(("auth.login", "success"), kinds)
		self.assertIn(("account.created", "success"), kinds)
		self.assertTrue(all(e["ip"] for e in events if e["event"] == "auth.login"))

	def test_no_secret_reaches_audit_errors_or_activity_logs(self):
		s.fresh()
		haystacks = []
		haystacks += frappe.get_all(
			"Cloudy Audit Event",
			pluck="details",
			filters={"creation": [">", now_datetime() - timedelta(hours=2)]},
		)
		haystacks += frappe.db.sql(
			"select concat_ws(' ', error, method) from `tabError Log` where creation > %s",
			now_datetime() - timedelta(hours=2),
			pluck=True,
		)
		haystacks += frappe.db.sql(
			"select concat_ws(' ', subject, content) from `tabActivity Log` where creation > %s",
			now_datetime() - timedelta(hours=2),
			pluck=True,
		)
		text = "\n".join(h for h in haystacks if h)
		self.assertTrue(text)
		for secret in s.SECRETS_SEEN:
			if secret and len(secret) >= 8:
				self.assertNotIn(secret, text)

	def test_audit_events_are_append_only(self):
		s.fresh()
		name = frappe.get_all("Cloudy Audit Event", limit=1, pluck="name")[0]
		doc = frappe.get_doc("Cloudy Audit Event", name)
		doc.event = "tampered"
		with self.assertRaises(frappe.PermissionError):
			doc.save(ignore_permissions=True)
		with self.assertRaises(frappe.PermissionError):
			frappe.delete_doc("Cloudy Audit Event", name, ignore_permissions=True)
		frappe.db.rollback()


if __name__ == "__main__":
	unittest.main()


class TestEdgeForwarding(Base):
	"""Regression (M3): nginx dropped the server-level proxy headers in locations that set their own,
	so the application saw the edge's address for every client and the backend's Host."""

	def own_address(self) -> str:
		import socket
		from urllib.parse import urlsplit

		with socket.create_connection((urlsplit(s.EDGE).hostname, urlsplit(s.EDGE).port or 80)) as sock:
			return sock.getsockname()[0]

	def test_client_address_reaches_the_application(self):
		address = s.make_user()
		self.assertEqual(Client().login(address, "wrong-password").status_code, 401)
		s.fresh()
		ip = frappe.db.get_value(
			"Cloudy Audit Event", {"event": "auth.login", "subject": address}, "ip", order_by="creation desc"
		)
		self.assertEqual(ip, self.own_address())

	def test_browser_origin_is_compared_with_the_public_host(self):
		from urllib.parse import urlsplit

		origin = f"http://{urlsplit(s.EDGE).netloc}"
		same = Client().post("/auth/recovery", {"email": s.email("o")}, headers={"Origin": origin})
		self.assertEqual(same.status_code, 202)
		other = Client().post(
			"/auth/recovery", {"email": s.email("o")}, headers={"Origin": "http://evil.example"}
		)
		self.assertEqual(problem(other)["code"], "origin_not_allowed")

	def test_forwarded_headers_from_other_sources_are_ignored(self):
		# The suite reaches the edge from a container, not from the trusted gateway (AP-4): forged
		# client address, scheme and host must change nothing.
		address = s.make_user()
		forged = {
			"X-Forwarded-For": "203.0.113.9",
			"X-Forwarded-Proto": "https",
			"X-Forwarded-Host": "evil.example",
			"Forwarded": "for=203.0.113.9;proto=https;host=evil.example",
		}
		client = Client()
		self.assertEqual(client.login(address, "wrong-password", headers=forged).status_code, 401)
		s.fresh()
		ip = frappe.db.get_value(
			"Cloudy Audit Event", {"event": "auth.login", "subject": address}, "ip", order_by="creation desc"
		)
		self.assertEqual(ip, self.own_address())
		response = client.login(address, headers=forged)
		self.assertEqual(response.status_code, 200)
		self.assertFalse(client.cookie_attributes("sid").secure, "Secure cookie on a plain-HTTP request")
		refused = Client().post(
			"/auth/recovery",
			{"email": s.email("o")},
			headers={"Origin": "http://evil.example", "X-Forwarded-Host": "evil.example"},
		)
		self.assertEqual(problem(refused)["code"], "origin_not_allowed")

	def test_internal_api_is_not_reachable_through_the_edge(self):
		for route in ("internal/transfer/open", "internal/storage/volume", "internal"):
			response = Client().raw(
				"POST", f"/api/cloudy/v1/{route}", json={}, headers={"X-Cloudy-Service": "v1:0:00"}
			)
			self.assertEqual(response.status_code, 404, route)
