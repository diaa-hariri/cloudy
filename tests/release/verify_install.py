"""Functional, security and native-API verification of a fresh Cloudy installation (release CI).

usage: CLOUDY_URL=https://cloudy.test [CLOUDY_CA_FILE=ca.crt] python3 -I verify_install.py ACCOUNTS_FILE
ACCOUNTS_FILE comes from bootstrap.py (administrator, then two users). Everything this suite creates is
permanently deleted at the end and the storage usage must return to its starting value. Standard library only.
Adapted from the verification suite of the public demonstration server.
"""
from __future__ import annotations

import base64, hashlib, json, os, secrets, sys, time, urllib.parse, urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from cloudy_client import API, BASE, Client as _Client, png, read_accounts, tus  # noqa: E402

ACCOUNTS = read_accounts(sys.argv[1])
CREDS = {row[0]: row[1] for row in ACCOUNTS}
A, B = ACCOUNTS[1][0], ACCOUNTS[2][0]
HTTPS = BASE.startswith("https://")
results: list[tuple[bool, str, str]] = []


class Client(_Client):
	def login(self, email):
		return super().login(email, CREDS[email])


def check(name, cond, detail=""):
	results.append((bool(cond), name, "" if cond else str(detail)[:300]))
	print(("  ok    " if cond else "  FAIL  ") + name + ("" if cond else f"  — {str(detail)[:300]}"), flush=True)
	return cond


def usage(c):
	st, j = c.api("GET", "/storage/usage")
	return j.get("used_bytes", j.get("used", j.get("total", {}).get("used") if isinstance(j.get("total"), dict) else None)), j


def realtime(c):
	"""socket.io handshake with the session cookie: the realtime service accepts the site namespace only
	after checking the session with the web service (Engine.IO v4 long-polling, enough to prove the path)."""
	host = urllib.parse.urlsplit(BASE).netloc
	hdr = {"Origin": BASE, "Accept": "*/*"}
	st, _, raw = c.req("GET", BASE + "/socket.io/?EIO=4&transport=polling", headers=hdr)
	ok = st == 200 and raw[:1] == b"0"
	check("realtime: Engine.IO handshake", ok, (st, raw[:80]))
	if not ok:
		return
	sid = json.loads(raw[1:])["sid"]
	url = BASE + f"/socket.io/?EIO=4&transport=polling&sid={sid}"
	c.req("POST", url, data=b"40/cloudy.localhost,", headers={**hdr, "Content-Type": "text/plain;charset=UTF-8"})
	st, _, raw = c.req("GET", url, headers=hdr)
	check("realtime: signed-in session admitted to the site namespace", st == 200 and b"40/cloudy.localhost," in raw and b"44/" not in raw, (st, raw[:120]))
	st, _, _ = c.req("GET", BASE + "/socket.io/?EIO=4&transport=polling", headers={"Origin": "https://evil.example"})
	check("realtime: foreign Origin refused", st == 403, st)


def generic_api_refused(who, c):
	"""Frappe's own functions stay closed to everyone but its System Managers: by path, and by the `cmd` parameter,
	which Frappe runs instead of the requested path (fixed in 1.3.2). Includes every way to hand it a PDF."""
	csrf = {"X-Frappe-CSRF-Token": c.csrf} if c.csrf else {}
	pdf = b"%PDF-1.4\n1 0 obj<</Type/Catalog>>endobj\ntrailer<</Root 1 0 R>>\n%%EOF"

	def upload(url, **fields):
		b = "cloudy-release-test"
		parts = "".join(f'--{b}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n' for k, v in fields.items())
		data = (parts + f'--{b}\r\nContent-Disposition: form-data; name="file"; filename="x.pdf"\r\nContent-Type: application/pdf\r\n\r\n').encode() + pdf + f"\r\n--{b}--\r\n".encode()
		return c.req("POST", url, data=data, headers={**csrf, "Content-Type": f"multipart/form-data; boundary={b}"})[0]

	print_args = "doctype=User&name=Guest"
	calls = {
		"ping by path": c.req("GET", BASE + "/api/method/ping")[0],
		"PDF upload by path": upload(BASE + "/api/method/upload_file"),
		"print PDF by path": c.req("GET", BASE + "/api/method/frappe.utils.print_format.download_pdf?" + print_args)[0],
		"print view": c.req("GET", BASE + "/printview?" + print_args)[0],
	}
	# The edge drops the query of the health addresses: the normal answer there is right.
	st, _, raw = c.req("GET", API + "/health/live?cmd=ping")
	calls["cmd in the query of /health/live"] = 404 if st == 200 and json.loads(raw) == {"status": "ok"} else (st, raw[:40])
	for route in ("/health/live", "/discovery", "/session"):
		if route != "/health/live":
			calls[f"cmd in the query of {route}"] = c.req("GET", API + route + "?cmd=ping")[0]
		calls[f"cmd in the JSON of {route}"] = c.req("POST", API + route, body={"cmd": "ping"}, headers=csrf)[0]
		calls[f"cmd in the form of {route}"] = c.req("POST", API + route, form={"cmd": "ping"}, headers=csrf)[0]
	calls["cmd=upload_file with a PDF"] = upload(API + "/session", cmd="upload_file", is_private=1)
	calls["cmd=download_pdf"] = c.req("GET", API + "/session?cmd=frappe.utils.print_format.download_pdf&" + print_args)[0]
	opened = {k: v for k, v in calls.items() if v != 404}
	# An older version (upgrade test, before the update) still has the `cmd` gap.
	if os.environ.get("CLOUDY_BEFORE_UPDATE"):
		opened = {k: v for k, v in opened.items() if not k.startswith("cmd")}
	check(f"generic Frappe functions refused, {who} ({len(calls)} ways)", not opened, opened)


def main():
	anon = Client()
	print("== edge, TLS, discovery")
	st, h, raw = anon.req("GET", BASE + "/.well-known/cloudy")
	disc = json.loads(raw) if st == 200 else {}
	check("discovery 200", st == 200, st)
	o = disc.get("auth", {}).get("oauth", {})
	check("discovery: OAuth PKCE S256", o.get("enabled") and o.get("code_challenge_methods") == ["S256"], o)
	check("discovery: registration not open", disc.get("registration", {}).get("open") is False, disc.get("registration"))
	if HTTPS:
		check("HSTS header", "max-age" in (h.get("Strict-Transport-Security") or ""), h.get("Strict-Transport-Security"))
	st, _, _ = anon.req("GET", API + "/health/ready"); check("health/ready 200", st == 200, st)
	st, _, _ = anon.req("GET", API + "/internal/media/claim"); check("internal API not reachable (404)", st == 404, st)
	st, h, _ = anon.req("GET", BASE + "/app"); check("Desk refuses guests", st in (301, 302, 303, 307, 308, 403, 404), st)
	st, _, raw = anon.req("GET", BASE + "/api/method/frappe.auth.get_logged_user"); check("Frappe API: guest gets no user", st != 200 or b"Guest" in raw, (st, raw[:80]))
	st, _, _ = anon.req("GET", API + "/account"); check("account requires auth (401)", st == 401, st)
	st, h, raw = anon.req("GET", BASE + "/signin", headers={"Accept": "text/html"})
	check("web app /signin served with CSP", st == 200 and "default-src 'none'" in (h.get("Content-Security-Policy") or ""), st)
	st, _, _ = anon.req("POST", API + "/auth/register", body={"email": "x@example.org", "password": "Very-long-pass-123", "full_name": "X"})
	check("public registration refused", st in (400, 403, 404, 409, 422), st)
	print("== web sign-in and session cookie")
	a = Client()
	check("wrong password refused (401)", Client().api("POST", "/auth/login", {"email": A, "password": "wrong-password-123"})[0] == 401)
	check("sign-in 200", a.login(A) == 200)
	ck = a.sid_cookie()
	check("sid cookie Secure + HttpOnly + SameSite", ck and (ck.secure or not HTTPS) and ck.has_nonstandard_attr("HttpOnly") and ck.has_nonstandard_attr("SameSite"),
	      ck and (ck.secure, ck._rest))
	st, acc = a.api("GET", "/account"); check("account 200", st == 200, st)
	realtime(a)
	csrf, a.csrf = a.csrf, None
	st, _ = a.api("POST", "/lens/albums", {"title": "csrf-probe"}); check("POST without CSRF token refused", st in (400, 403), st)
	a.csrf = csrf
	used0, _ = usage(a)
	check("storage usage readable", used0 is not None, _)

	generic_api_refused("guest", anon)
	generic_api_refused("signed-in user", a)
	print("== native OAuth (Authorization Code + PKCE, cloudy://oauth/callback)")
	verifier = secrets.token_urlsafe(48)
	challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
	redirect = "cloudy://oauth/callback"
	q = urllib.parse.urlencode({"client_id": "cloudy-apple", "redirect_uri": redirect, "code_challenge": challenge, "code_challenge_method": "S256", "state": "st-1", "response_type": "code"})
	st, j = a.api("GET", "/oauth/authorize?" + q); check("authorize request valid", st == 200 and j.get("client_id") == "cloudy-apple", (st, j))
	st, h, _ = anon.req("GET", BASE + "/oauth/authorize?" + q, headers={"Accept": "text/html"})
	check("browser /oauth/authorize served (consent page)", st in (200, 302, 303), st)
	bad = urllib.parse.urlencode({"client_id": "cloudy-apple", "redirect_uri": "https://evil.example/cb", "code_challenge": challenge, "code_challenge_method": "S256", "state": "x"})
	st, j = a.api("GET", "/oauth/authorize?" + bad); check("unregistered redirect URI refused", st >= 400, (st, j))
	st, j = a.api("POST", "/oauth/authorize", {"client_id": "cloudy-apple", "redirect_uri": redirect, "code_challenge": challenge, "code_challenge_method": "S256", "state": "st-1", "device_name": "Release verification (synthetic)"})
	back = urllib.parse.urlsplit(j.get("redirect_to", ""))
	params = urllib.parse.parse_qs(back.query)
	check("consent returns cloudy://oauth/callback with code + state", back.scheme == "cloudy" and params.get("state") == ["st-1"] and params.get("code"), (st, back.scheme))
	code = (params.get("code") or [""])[0]
	tok = Client()
	st, _, raw = tok.req("POST", API + "/oauth/token", form={"grant_type": "authorization_code", "client_id": "cloudy-apple", "code": code, "redirect_uri": redirect, "code_verifier": "wrong" + verifier[5:]})
	check("wrong PKCE verifier refused", st == 400 and b"invalid_grant" in raw, (st, raw[:100]))
	st, _, raw = tok.req("POST", API + "/oauth/token", form={"grant_type": "authorization_code", "client_id": "cloudy-apple", "code": code, "redirect_uri": redirect, "code_verifier": verifier})
	t1 = json.loads(raw) if st == 200 else {}
	check("token exchange 200 (access + refresh)", st == 200 and t1.get("access_token") and t1.get("refresh_token"), (st, raw[:120]))
	app = Client(); app.bearer = t1.get("access_token")
	st, j = app.api("GET", "/account"); check("bearer API call 200", st == 200, st)
	st, j = app.api("GET", "/lens/timeline"); check("bearer Lens timeline 200", st == 200, st)
	st, j = app.api("GET", "/drive/root"); check("bearer Drive root 200", st == 200, st)
	st, devs = a.api("GET", "/account/devices")
	check("app registered as a device", any(d.get("id") == t1.get("device_id") for d in devs.get("devices", [])), devs)
	st, _, raw = tok.req("POST", API + "/oauth/token", form={"grant_type": "refresh_token", "client_id": "cloudy-apple", "refresh_token": t1.get("refresh_token", "")})
	t2 = json.loads(raw) if st == 200 else {}
	check("refresh token rotation 200", st == 200 and t2.get("refresh_token") != t1.get("refresh_token"), (st, raw[:100]))
	st, _, raw = tok.req("POST", API + "/oauth/token", form={"grant_type": "refresh_token", "client_id": "cloudy-apple", "refresh_token": t1.get("refresh_token", "")})
	check("used refresh token refused", st == 400, (st, raw[:100]))
	st, _, _ = tok.req("POST", API + "/oauth/revoke", form={"token": t2.get("refresh_token", "")}); check("revocation 200", st == 200, st)
	app.bearer = t2.get("access_token"); st, _ = app.api("GET", "/account"); check("revoked token refused (401)", st == 401, st)

	print("== Lens: upload, processing, thumbnail, favourite, album, trash, restore, delete")
	data = png(secrets.randbelow(200) + 1)
	st, t = a.api("POST", "/lens/uploads", {"filename": "verify.png", "size": len(data), "content_type": "image/png", "sha256": hashlib.sha256(data).hexdigest()})
	check("lens upload ticket 201", st == 201, (st, t))
	ok, sts = tus(a, t, data) if st == 201 else (False, None); check("tus upload through the public edge", ok, sts)
	st, res = a.api("GET", f"/lens/uploads/{t.get('upload_id')}"); asset = (res.get("asset") or {}); aid = asset.get("id") if isinstance(asset, dict) else asset
	check("upload committed → asset", res.get("state") == "committed" and aid, res)
	deadline, info = time.time() + 180, {}
	while aid and time.time() < deadline:
		_, info = a.api("GET", f"/lens/assets/{aid}")
		if info.get("processing") in ("ready", "failed"):
			break
		time.sleep(2)
	check("media worker processed the photo (ready)", info.get("processing") == "ready", info.get("processing"))
	thumb = info.get("thumb") or (info.get("urls") or {}).get("thumb")
	if thumb:
		st, h, raw = a.req("GET", thumb if thumb.startswith("http") else BASE + thumb)
		check("thumbnail served (image)", st == 200 and (h.get("Content-Type") or "").startswith("image/"), (st, h.get("Content-Type")))
	else:
		check("thumbnail URL present", False, list(info.keys()))
	st, _ = a.api("POST", "/lens/assets/bulk", {"ids": [aid], "action": "favorite"}); check("favourite", st == 200, st)
	st, al = a.api("POST", "/lens/albums", {"title": "Release verify album", "asset_ids": [aid]}); check("album created", st in (200, 201), (st, al))
	b = Client(); b.login(B)
	st, _ = b.api("GET", f"/lens/assets/{aid}"); check("isolation: other account cannot read the asset", st in (403, 404), st)
	st, _ = b.api("GET", f"/lens/albums/{al.get('id')}"); check("isolation: other account cannot read the album", st in (403, 404), st)
	if thumb:
		# Media links are signed capability URLs (TRANSFER.md §5): access control is on obtaining them (checked
		# above: the other account cannot read the asset), and they end when the owner's session ends.
		st, _, _ = Client().req("GET", (thumb if thumb.startswith("http") else BASE + thumb) + "x")
		check("tampered thumbnail link refused", st in (400, 401, 403, 404), st)
	used1, _ = usage(a); check("storage usage increased after upload", used1 is not None and used0 is not None and used1 > used0, (used0, used1))
	st, _ = a.api("POST", "/lens/assets/bulk", {"ids": [aid], "action": "trash"}); check("Lens trash", st == 200, st)
	st, tl = a.api("GET", "/lens/timeline?view=trash"); check("Lens trash view lists it", st == 200, st)
	st, _ = a.api("POST", "/lens/assets/bulk", {"ids": [aid], "action": "restore"}); check("Lens restore", st == 200, st)
	_, info = a.api("GET", f"/lens/assets/{aid}"); check("restored asset not trashed", not info.get("trashed"), info.get("trashed"))
	a.api("DELETE", f"/lens/albums/{al.get('id')}")
	a.api("POST", "/lens/assets/bulk", {"ids": [aid], "action": "trash"})
	st, _ = a.api("POST", "/lens/assets/bulk", {"ids": [aid], "action": "delete"}); check("Lens permanent delete", st == 200, st)

	print("== Drive: folder, upload, download, rename, search, share link, trash, restore, delete")
	st, root = a.api("GET", "/drive/root"); rid = root.get("id")
	name = f"release-verify-{secrets.token_hex(3)}"
	st, fol = a.api("POST", "/drive/folders", {"parent_id": rid, "name": name}); check("folder created", st in (200, 201), (st, fol))
	payload = b"Cloudy release verification file " + secrets.token_hex(8).encode() + b"\n"
	st, t = a.api("POST", "/drive/uploads", {"parent_id": fol.get("id"), "name": "check.txt", "size": len(payload), "content_type": "text/plain"})
	check("drive upload ticket 201", st == 201, (st, t))
	ok, sts = tus(a, t, payload) if st == 201 else (False, None); check("drive tus upload", ok, sts)
	st, res = a.api("GET", f"/drive/uploads/{t.get('upload_id')}"); node = res.get("node") or {}; nid = node.get("id")
	check("drive node created", bool(nid), res)
	st, dl = a.api("POST", f"/drive/nodes/{nid}/download", {"attachment": True})
	url = dl.get("url") or dl.get("href") or ""
	st2, h, body = a.req("GET", url if url.startswith("http") else BASE + url) if url else (0, {}, b"")
	check("download returns identical bytes", st2 == 200 and body == payload, (st, st2, len(body)))
	# Links are capability URLs bound to the issuing session (TRANSFER.md §5): signing out ends them.
	c2 = Client(); c2.login(A)
	_, dl2 = c2.api("POST", f"/drive/nodes/{nid}/download", {"attachment": True})
	url2 = dl2.get("url") or ""
	c2.api("POST", "/auth/logout", {})
	time.sleep(7)
	st3, _, _ = Client().req("GET", url2 if url2.startswith("http") else BASE + url2)
	check("download link ends when its session signs out", st3 in (401, 403, 404, 410), st3)
	st, _ = b.api("GET", f"/drive/nodes/{nid}"); check("isolation: other account cannot read the file", st in (403, 404), st)
	st, _ = b.api("POST", f"/drive/nodes/{nid}/download", {}); check("isolation: other account cannot download", st in (403, 404), st)
	_, cur = a.api("GET", f"/drive/nodes/{nid}")
	st, n2 = a.api("PATCH", f"/drive/nodes/{nid}", {"name": "check-renamed.txt", "version": cur.get("metadata_version", 0)}); check("rename", st == 200, (st, n2))
	time.sleep(2)
	st, sr = a.api("GET", "/drive/search?q=check-renamed"); check("Drive search finds it", st == 200 and "check-renamed" in json.dumps(sr), st)
	exp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() + 7 * 86400))
	st, link = a.api("POST", "/links", {"target_type": "drive_node", "target_id": nid, "allow_download": True, "expires_at": exp})
	tokn = (link.get("url") or "").rstrip("/").split("/")[-1] if st in (200, 201) else ""
	check("share link created", st in (200, 201) and tokn, (st, link))
	if tokn:
		st, _, _ = Client().req("GET", API + f"/public/links/{tokn}"); check("share link works anonymously", st == 200, st)
		a.api("POST", f"/links/{link.get('id')}/revoke", {})
		st, _, _ = Client().req("GET", API + f"/public/links/{tokn}"); check("revoked share link refused", st in (404, 410), st)
	st, _ = a.api("POST", f"/drive/nodes/{nid}/trash", {}); check("Drive trash", st == 200, st)
	st, tr = a.api("GET", "/drive/trash"); check("Drive trash lists it", nid in json.dumps(tr), st)
	st, _ = a.api("POST", f"/drive/nodes/{nid}/restore", {}); check("Drive restore", st == 200, st)
	a.api("POST", f"/drive/nodes/{fol.get('id')}/trash", {})
	st, _ = a.api("DELETE", f"/drive/nodes/{fol.get('id')}"); check("Drive permanent delete", st in (200, 204), st)
	time.sleep(3)
	used2, _ = usage(a); check("storage usage back to start after permanent deletion", used2 == used0, (used0, used1, used2))

	failed = [r for r in results if not r[0]]
	print(f"\n{len(results) - len(failed)}/{len(results)} checks passed")
	sys.exit(1 if failed else 0)


main()
