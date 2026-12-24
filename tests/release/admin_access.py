"""Access control for the two kinds of administrator (release CI), on an installed, running Cloudy.

usage: CLOUDY_URL=... [CLOUDY_CA_FILE=ca.crt] python3 -I admin_access.py ACCOUNTS_FILE ADMIN_PASSWORD_FILE

- a Cloudy administrator uses Cloudy's administration, never Frappe's own functions
- Frappe's break-glass "Administrator" uses them only after enrolling two-factor authentication, only at their own
  addresses, and never through the Cloudy API (`cmd` parameter)
Two-factor authentication of "Administrator" is switched off again at the end, so the test can be repeated.
"""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from cloudy_client import API, BASE, Client, read_accounts, totp_fresh  # noqa: E402

failed = []


def check(name, cond, detail=""):
	print(("  ok    " if cond else "  FAIL  ") + name + ("" if cond else f"  — {str(detail)[:300]}"), flush=True)
	if not cond:
		failed.append(name)


def signed_in(email, password, secret=None):
	"""A signed-in client. The server refuses a code whose 30 seconds were already used, here perhaps by the test
	script that ran just before this one: wait for the next code then."""
	for attempt in range(3):
		c = Client()
		st = c.login(email, password, secret)
		if st == 200:
			return c
		print(f"  ...   sign-in of {email} answered {st}, waiting for the next code", flush=True)
		time.sleep(31 - time.time() % 30)
	sys.exit(f"  FAIL  {email} cannot sign in ({st})")


def cmd_statuses(c):
	csrf = {"X-Frappe-CSRF-Token": c.csrf}
	return [
		c.req("GET", API + "/session?cmd=ping")[0],
		c.req("POST", API + "/session", body={"cmd": "ping"}, headers=csrf)[0],
		c.req("POST", API + "/session", form={"cmd": "ping"}, headers=csrf)[0],
		c.req("GET", API + "/session?cmd=frappe.client.get_list&doctype=User")[0],
	]


email, password, secret = read_accounts(sys.argv[1])[0][:3]
owner = signed_in(email, password, secret)
st, _ = owner.api("GET", "/admin/users")
check("Cloudy administrator reaches the administration", st == 200, st)
st = [owner.req("GET", BASE + p)[0] for p in ("/api/method/ping", "/api/resource/User")]
check("Cloudy administrator: Frappe functions refused by address", st == [404, 404], st)
st = cmd_statuses(owner)
check("Cloudy administrator: Frappe functions refused through `cmd`", set(st) == {404}, st)

with open(sys.argv[2]) as f:
	root_password = f.read().strip()
root = signed_in("Administrator", root_password)
st = root.req("GET", BASE + "/api/method/ping")[0]
check("Frappe administrator without two-factor: Frappe functions closed", st == 403, st)
st = cmd_statuses(root)
check("Frappe administrator without two-factor: `cmd` refused", set(st) == {404}, st)
st, j = root.api("POST", "/account/two-factor/setup", {"password": root_password})
check("Frappe administrator enrols two-factor", st in (200, 201), st)
code = j.get("secret", "")
st, _ = root.api("POST", "/account/two-factor/confirm", {"code": totp_fresh(code)})
check("Frappe administrator confirms two-factor", st in (200, 201), st)
root = signed_in("Administrator", root_password, code)
st, _, raw = root.req("GET", BASE + "/api/method/ping")
check("Frappe administrator with two-factor: Frappe functions open at their address", st == 200 and b"pong" in raw, st)
st, h, _ = root.req("GET", BASE + "/desk")
to = (h.get("Location") or "").removeprefix(BASE)
check("Frappe administrator with two-factor: Desk opens", st == 200 or (300 < st < 400 and to.startswith(("/desk", "/app"))), (st, to))
st = cmd_statuses(root)
check("Frappe administrator with two-factor: `cmd` refused on the Cloudy API", set(st) == {404}, st)
st, _ = root.api("POST", "/account/two-factor/disable", {"password": root_password, "code": totp_fresh(code)})
check("two-factor of the test administrator switched off again", st in (200, 204), st)
if failed:
	sys.exit(f"{len(failed)} access checks failed")
print("administrator access checks passed")
