"""Helpers for the end-to-end suite: an HTTP client for the edge and synthetic fixtures.

The suite runs inside the bench container (`cloudy.sh check`) against the edge (http://edge:8080),
exactly like a browser would. Frappe is used only to create synthetic accounts, read captured
e-mail, reset rate limits and inspect state; it never replaces the HTTP path under test.
All accounts use the reserved domain cloudy-test.example (RFC 2606) and are deleted afterwards.
"""

from __future__ import annotations

import os
import re
import time
import uuid

import frappe
import pyotp
import requests

EDGE = os.environ.get("CLOUDY_EDGE", "http://edge:8080")
API = EDGE + "/api/cloudy/v1"
SITE = os.environ.get("CLOUDY_SITE", "cloudy.localhost")
DOMAIN = "cloudy-test.example"
RUN = uuid.uuid4().hex[:8]
# Strong synthetic passwords, unique per run (also used to prove they never reach logs).
PASSWORD = f"Sky-{uuid.uuid4().hex[:12]}-Harbor!"
NEW_PASSWORD = f"River-{uuid.uuid4().hex[:12]}-Lantern?"
TOKEN_IN_LINK = re.compile(r"#token=([A-Za-z0-9_-]{43})")
SECRETS_SEEN: set[str] = {PASSWORD, NEW_PASSWORD}
# TOTP of administrators created by make_user (administrators must use 2FA).
TOTP: dict[str, pyotp.TOTP] = {}
_LAST_STEP: dict[str, int] = {}
USER_AGENT = "cloudy-e2e (python-requests)"


def connect():
	frappe.init(SITE, sites_path=os.environ.get("CLOUDY_SITES_PATH", "."))
	frappe.connect()
	frappe.set_user("Administrator")
	from cloudy_core.devguard import require_disposable

	require_disposable("run the integration suite")  # it creates and deletes accounts


def fresh():
	"""End the current read snapshot so changes committed by the server become visible."""
	frappe.db.commit()


def email(label: str) -> str:
	return f"{label}-{RUN}-{uuid.uuid4().hex[:6]}@{DOMAIN}"


def reset_limits():
	from cloudy_core import ratelimit

	ratelimit.reset_all()


def make_user(label="user", apps=("lens", "drive"), admin=False, password=PASSWORD, two_factor=None) -> str:
	"""Synthetic account. Administrators are enrolled in TOTP unless two_factor=False."""
	from cloudy_core import audit
	from cloudy_core.identity import accounts

	address = email(label)
	accounts.provision(
		address,
		f"Test {label.title()}",
		password=password,
		apps={a: a in apps for a in accounts.app_roles()},
		admin=admin,
		created_via="admin",
		email_verified=True,
	)
	if two_factor if two_factor is not None else admin:
		TOTP[address] = enroll_totp(address)
	audit.flush()
	frappe.db.commit()
	return address


def enroll_totp(address: str) -> pyotp.TOTP:
	"""Fixture shortcut for a confirmed enrollment (the API flow itself is tested in TestTwoFactor)."""
	from cloudy_core.identity import twofactor
	from frappe.twofactor import set_default
	from frappe.utils.password import encrypt

	secret = pyotp.random_base32()
	SECRETS_SEEN.add(secret)
	set_default(address + "_otpsecret", encrypt(secret))
	set_default(address + "_otplogin", 1)
	twofactor._set_flag(address, True)
	return pyotp.TOTP(secret)


def totp_code(address: str, totp: pyotp.TOTP) -> str:
	"""A code for a step not used before (each code is accepted once): waits for the next step if needed."""
	step = int(time.time() // 30) + 1
	if _LAST_STEP.get(address, 0) >= step:
		time.sleep((_LAST_STEP[address] + 1) * 30 - time.time() + 0.5)
		step = _LAST_STEP[address] + 1
	_LAST_STEP[address] = step
	return totp.at(step * 30)


def admin_totp() -> pyotp.TOTP:
	with open("/home/frappe/cloudy/state/admin_totp_secret") as f:
		secret = f.read().strip()
	SECRETS_SEEN.add(secret)
	return pyotp.TOTP(secret)


def admin_password() -> str:
	with open("/home/frappe/cloudy/state/admin_password") as f:
		return f.read().strip()


def drain_jobs(timeout: float = 20) -> None:
	"""Wait until the `short` queue (password-reset delivery) has no queued or running job."""
	from frappe.utils.background_jobs import get_queue
	from rq.registry import StartedJobRegistry

	queue = get_queue("short")
	deadline = time.monotonic() + timeout
	while time.monotonic() < deadline:
		if queue.count == 0 and StartedJobRegistry(queue=queue).count == 0:
			return
		time.sleep(0.1)
	raise AssertionError("background jobs did not finish")


def captured(address: str, wait: float = 5) -> list[dict]:
	"""Captured mail for an address, once queued deliveries have run (polls briefly for late ones)."""
	from cloudy_core import mail

	drain_jobs()
	deadline = time.monotonic() + wait
	while True:
		messages = mail.captured(address)
		if messages or time.monotonic() >= deadline:
			return messages
		time.sleep(0.1)


def link_token(message: dict) -> str:
	match = TOKEN_IN_LINK.search(message["body"])
	assert match, "no token link in message"
	SECRETS_SEEN.add(match.group(1))
	return match.group(1)


def set_settings(**values):
	doc = frappe.get_doc("Cloudy Settings")
	doc.update(values)
	doc.save(ignore_permissions=True)
	frappe.db.commit()


def write_secrets_for_log_scan():
	"""cloudy.sh greps the edge and application logs for these synthetic secrets, then deletes the file."""
	path = os.environ.get("CLOUDY_E2E_SECRETS")
	if not path:
		return
	fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
	with os.fdopen(fd, "w") as f:
		f.write("\n".join(sorted(x for x in SECRETS_SEEN if x and len(x) >= 8)) + "\n")


def cleanup():
	from cloudy_core.devguard import require_disposable

	require_disposable("delete synthetic test data")
	write_secrets_for_log_scan()  # every suite ends here: cloudy.sh then greps the logs for them
	fresh()
	# Devices (and their sessions) this suite created for built-in users such as Administrator.
	for device in frappe.get_all(
		"Cloudy Device",
		filters={"user_agent": USER_AGENT},
		fields=["name", "session_hash"],
	):
		if device.session_hash:
			frappe.db.sql("delete from `tabSessions` where sid = %s", device.session_hash)
		frappe.db.delete("Cloudy Device", device.name)
	users = frappe.get_all("User", filters={"name": ["like", f"%@{DOMAIN}"]}, pluck="name")
	# Basket, Agenda, Tempo and the shared Core tables (D-190): their own account-purge hooks.
	for path in frappe.get_hooks("cloudy_account_purge"):
		if path.split(".")[0] in (
			"cloudy_basket",
			"cloudy_agenda",
			"cloudy_tempo",
			"cloudy_flow",
		) or path.startswith(("cloudy_core.collab.", "cloudy_core.reminders.")):
			for user in users:
				frappe.get_attr(path)(user)
	if users and frappe.db.table_exists("Drive Node"):
		nodes = frappe.get_all("Drive Node", filters={"owner_user": ["in", users]}, pluck="name")
		if nodes:
			for doctype in ("Drive Version", "Drive Grant", "Drive Favorite"):
				frappe.db.delete(doctype, {"node": ["in", nodes]})
			frappe.db.delete("Drive Node", {"name": ["in", nodes]})
		frappe.db.delete("Drive Grant", {"user": ["in", users]})
		frappe.db.delete("Drive Favorite", {"user": ["in", users]})
		frappe.db.delete("Drive Change", {"space_user": ["in", users]})
		frappe.db.delete("Drive Upload", {"user": ["in", users]})
	if frappe.db.table_exists("Lens Duplicate Group"):  # duplicate review and stacks of test libraries
		like = f"%@{DOMAIN}"
		for doctype in ("Lens Duplicate Group", "Lens Stack"):
			frappe.db.sql(f"delete from `tab{doctype}` where owner_user like %s", like)
		for table in ("cloudy_lens_dup_pair", "cloudy_lens_ocr", "cloudy_lens_clip"):
			if frappe.db.sql(f"show tables like '{table}'"):
				frappe.db.sql(f"delete from {table} where owner_user like %s", like)
	if frappe.db.sql("show tables like 'cloudy_lens_device_library'"):  # album sync of test accounts (D-175)
		from cloudy_lens import devicesync

		for owner in frappe.db.sql_list(
			"select distinct owner_user from cloudy_lens_device_library where owner_user like %s",
			f"%@{DOMAIN}",
		):
			devicesync.forget_user(owner)
	if frappe.db.sql("show tables like 'cloudy_lens_organize'"):  # library organisation of test accounts
		from cloudy_lens import organize

		for owner in frappe.db.sql_list(
			"select user from cloudy_lens_organize where user like %s union "
			"select user from cloudy_lens_organize_album where user like %s",
			(f"%@{DOMAIN}", f"%@{DOMAIN}"),
		):
			organize.forget_user(owner)
	if frappe.db.table_exists("Lens Face"):  # also rows of test users an interrupted run already removed
		for doctype in ("Lens Face", "Lens Person"):
			frappe.db.sql(f"delete from `tab{doctype}` where owner_user like %s", f"%@{DOMAIN}")
	if users and frappe.db.table_exists("Lens Asset"):
		albums = frappe.get_all("Lens Album", filters={"owner_user": ["in", users]}, pluck="name")
		if albums:
			frappe.db.delete("Lens Album Item", {"album": ["in", albums]})
			frappe.db.delete("Lens Album", {"name": ["in", albums]})
		# Assets first: a worker's late report holds the asset row, so faces deleted afterwards are all of them.
		# Background jobs (detection, smart search) may still touch these rows: start over on a conflict.
		for attempt in range(5):
			try:
				frappe.db.delete("Lens Asset", {"owner_user": ["in", users]})
				break
			except frappe.QueryDeadlockError:
				frappe.db.rollback()
				time.sleep(1 + attempt)
		frappe.db.delete("Lens Face", {"owner_user": ["in", users]})
		frappe.db.delete("Lens Person", {"owner_user": ["in", users]})
		frappe.db.delete("Lens Upload", {"user": ["in", users]})
	for user in users:
		blobs = frappe.get_all("Cloudy Blob", filters={"user": user}, pluck="name")
		if blobs:  # media items share their Blob's name and would otherwise stay queued
			frappe.db.delete("Cloudy Media Item", {"name": ["in", blobs]})
		for doctype in (
			"Cloudy Object Ref",
			"Cloudy Upload Session",
			"Cloudy Storage Reservation",
			"Cloudy Blob",
		):
			frappe.db.delete(doctype, {"user": user})
		frappe.db.delete("Cloudy Device", {"user": user})
		frappe.db.delete("Cloudy Account", {"user": user})
		frappe.db.delete("Cloudy Token", {"user": user})
		frappe.db.sql("delete from `tabSessions` where user = %s", user)
		frappe.delete_doc("User", user, ignore_permissions=True, force=True, delete_permanently=True)
	frappe.db.delete("Cloudy Token", {"email": ["like", f"%@{DOMAIN}"]})
	frappe.db.delete("Cloudy Invitation", {"email": ["like", f"%@{DOMAIN}"]})
	# Frappe creates a Contact per User; delete it with its child rows (and any orphans left behind).
	for contact in frappe.get_all(
		"Contact Email", filters={"email_id": ["like", f"%@{DOMAIN}"]}, pluck="parent"
	):
		if frappe.db.exists("Contact", contact):
			frappe.delete_doc(
				"Contact", contact, ignore_permissions=True, force=True, delete_permanently=True
			)
	frappe.db.delete("Contact Email", {"email_id": ["like", f"%@{DOMAIN}"]})
	frappe.db.commit()


class Client:
	def __init__(self):
		self.http = requests.Session()
		self.http.headers["User-Agent"] = USER_AGENT
		self.csrf: str | None = None

	def call(self, method: str, path: str, body=None, headers=None, csrf=True) -> requests.Response:
		h = {"Accept": "application/json"}
		if csrf and self.csrf and method != "GET":
			h["X-Frappe-CSRF-Token"] = self.csrf
		h.update(headers or {})
		kwargs = {"json": body} if body is not None else {}
		return self.http.request(method, API + path, headers=h, allow_redirects=False, timeout=30, **kwargs)

	def get(self, path, **kw):
		return self.call("GET", path, **kw)

	def post(self, path, body=None, **kw):
		return self.call("POST", path, body, **kw)

	def raw(self, method: str, url: str, **kw) -> requests.Response:
		kw.setdefault("allow_redirects", False)
		kw.setdefault("timeout", 30)
		return self.http.request(method, EDGE + url, **kw)

	def login(
		self,
		address: str,
		password: str = PASSWORD,
		totp: pyotp.TOTP | None = None,
		device=None,
		headers=None,
	):
		body = {"email": address, "password": password}
		if device:
			body["device"] = device
		response = self.post("/auth/login", body, headers=headers)
		if totp is None and response.status_code == 202:
			totp = TOTP.get(address) or (admin_totp() if address == "Administrator" else None)
		if response.status_code == 202 and totp is not None:
			code = totp_code(address, totp)  # a step never used before (replay protection)
			response = self.post(
				"/auth/login/two-factor",
				{"challenge": response.json()["challenge"], "code": code},
			)
		if response.status_code == 200:
			self.csrf = response.json()["csrf_token"]
			SECRETS_SEEN.add(self.csrf)
			SECRETS_SEEN.add(self.sid)
		return response

	@property
	def sid(self) -> str | None:
		return self.http.cookies.get("sid")

	def cookie_attributes(self, name: str):
		for cookie in self.http.cookies:
			if cookie.name == name:
				return cookie
		return None


def problem(response: requests.Response) -> dict:
	assert response.headers.get("Content-Type", "").startswith("application/problem+json"), (
		response.status_code,
		response.headers.get("Content-Type"),
		response.text[:300],
	)
	return response.json()


def without_request_id(body: dict) -> dict:
	return {k: v for k, v in body.items() if k != "request_id"}
