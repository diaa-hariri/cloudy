"""First steps on a fresh installation, as a new owner would take them, through the public API only.

usage: CLOUDY_URL=https://cloudy.test python3 -I bootstrap.py INVITE_LINK ACCOUNTS_FILE

1. accept the administrator invitation printed by `./cloudy install` (choose a name and password);
2. sign in, enrol two-factor authentication (required for administrators), sign in again with a code;
3. create two user accounts in Administration and activate them with their activation links.
ACCOUNTS_FILE receives `email<TAB>password[<TAB>totp-secret]` lines (admin first), mode 0600; nothing is printed.
"""
from __future__ import annotations

import os
import secrets
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from cloudy_client import Client, totp_fresh  # noqa: E402


def password() -> str:
	return secrets.token_urlsafe(18) + "-Aa7"


def token_of(link: str) -> str:
	if "#token=" not in link:
		sys.exit("bootstrap: no token in the link")
	return link.split("#token=", 1)[1].strip()


def need(cond, what, detail=""):
	if not cond:
		sys.exit(f"bootstrap: {what} failed {str(detail)[:300]}")
	print(f"  ok    {what}", flush=True)


def main():
	invite, out = sys.argv[1], sys.argv[2]
	admin_email = "owner@cloudy.test"
	admin_pw = password()
	anon = Client()
	st, j = anon.api("POST", "/auth/invitations/check", {"token": token_of(invite)})
	need(st == 200, "invitation link valid", (st, j))
	admin_email = j.get("email", admin_email)
	st, j = anon.api("POST", "/auth/invitations/accept", {"token": token_of(invite), "full_name": "Release Test Owner", "password": admin_pw})
	need(st == 201, "administrator invitation accepted", (st, j))

	a = Client()
	need(a.login(admin_email, admin_pw) == 200, "administrator signs in (before two-factor enrolment)")
	st, j = a.api("POST", "/account/two-factor/setup", {"password": admin_pw})
	need(st in (200, 201) and j.get("secret"), "two-factor enrolment started", (st, j))
	secret = j["secret"]
	st, j = a.api("POST", "/account/two-factor/confirm", {"code": totp_fresh(secret)})
	need(st in (200, 201), "two-factor enrolment confirmed", (st, j))
	a.api("POST", "/auth/logout", {})

	a = Client()
	need(a.login(admin_email, admin_pw) == 202, "sign-in now asks for a code")
	a = Client()
	need(a.login(admin_email, admin_pw, secret) == 200, "sign-in with password and code")

	lines = [f"{admin_email}\t{admin_pw}\t{secret}"]
	for n in (1, 2):
		email = f"user{n}@cloudy.test"
		st, j = a.api("POST", "/admin/users", {"email": email, "full_name": f"Release Test User {n}", "apps": {"lens": True, "drive": True}})
		need(st == 201 and j.get("activation_url"), f"administrator creates {email}", (st, j))
		pw = password()
		st, j2 = Client().api("POST", "/auth/activation/complete", {"token": token_of(j["activation_url"]), "password": pw})
		need(st in (200, 201), f"{email} activated with its link", (st, j2))
		need(Client().login(email, pw) == 200, f"{email} signs in")
		lines.append(f"{email}\t{pw}")
	fd = os.open(out, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
	os.write(fd, ("\n".join(lines) + "\n").encode())
	os.close(fd)


main()
