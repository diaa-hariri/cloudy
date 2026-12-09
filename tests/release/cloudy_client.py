"""Minimal Cloudy API client for the release tests (Python standard library only).

Used by bootstrap.py, persistence.py and verify_install.py against a fresh installation made from the release
package. Set CLOUDY_CA_FILE to trust a private certificate authority (Caddy's internal CA in CI).
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import http.cookiejar
import json
import os
import ssl
import struct
import time
import urllib.error
import urllib.parse
import urllib.request
import zlib

BASE = os.environ.get("CLOUDY_URL", "").rstrip("/")
API = BASE + "/api/cloudy/v1"
_ctx = ssl.create_default_context(cafile=os.environ.get("CLOUDY_CA_FILE") or None)


class NoRedirect(urllib.request.HTTPRedirectHandler):
	def redirect_request(self, *a, **k):
		return None


class Client:
	def __init__(self):
		self.jar = http.cookiejar.CookieJar()
		self.op = urllib.request.build_opener(
			urllib.request.HTTPCookieProcessor(self.jar), urllib.request.HTTPSHandler(context=_ctx), NoRedirect
		)
		self.csrf = None
		self.bearer = None

	def req(self, method, url, body=None, form=None, data=None, headers=None):
		h = {"Accept": "application/json", "User-Agent": "cloudy-release-test/1.0", **(headers or {})}
		if body is not None:
			data, h["Content-Type"] = json.dumps(body).encode(), "application/json"
		if form is not None:
			data, h["Content-Type"] = urllib.parse.urlencode(form).encode(), "application/x-www-form-urlencoded"
		if self.csrf and method not in ("GET", "HEAD") and url.startswith(API):
			h["X-Frappe-CSRF-Token"] = self.csrf
		if self.bearer:
			h["Authorization"] = "Bearer " + self.bearer
		r = urllib.request.Request(url, data=data, headers=h, method=method)
		try:
			with self.op.open(r, timeout=120) as resp:
				return resp.status, resp.headers, resp.read()
		except urllib.error.HTTPError as e:
			return e.code, e.headers, e.read()

	def api(self, method, path, body=None, **kw):
		st, _h, raw = self.req(method, API + path, body=body, **kw)
		try:
			j = json.loads(raw) if raw else {}
		except ValueError:
			j = {"_raw": raw[:200].decode(errors="replace")}
		return st, j

	def login(self, email, password, totp_secret=None):
		st, j = self.api("POST", "/auth/login", {"email": email, "password": password})
		if st == 202 and j.get("status") == "two_factor_required":
			if not totp_secret:
				return st
			st, j = self.api("POST", "/auth/login/two-factor", {"challenge": j["challenge"], "code": totp_fresh(totp_secret)})
		if st == 200:
			self.csrf = j.get("csrf_token")
		return st

	def sid_cookie(self):
		return next((c for c in self.jar if c.name == "sid"), None)


def totp(secret: str, at: float | None = None) -> str:
	key = base64.b32decode(secret.upper() + "=" * (-len(secret) % 8))
	counter = int((time.time() if at is None else at) // 30)
	digest = hmac.new(key, struct.pack(">Q", counter), hashlib.sha1).digest()
	o = digest[-1] & 0x0F
	return f"{(struct.unpack('>I', digest[o:o + 4])[0] & 0x7FFFFFFF) % 1_000_000:06d}"


_last_window = {}


def totp_fresh(secret: str) -> str:
	"""A code from a time window not used before by this process (servers refuse a replayed code)."""
	w = int(time.time() // 30)
	if _last_window.get(secret) == w:
		time.sleep(30 - time.time() % 30 + 1)
		w = int(time.time() // 30)
	_last_window[secret] = w
	return totp(secret)


def png(seed: int, w=96, h=64) -> bytes:
	"""A small valid RGB PNG, different per seed (so Lens never sees it as a duplicate)."""
	rows = b"".join(
		b"\x00" + bytes(v for x in range(w) for v in ((x * 3 + seed) % 256, (y * 4 + seed * 7) % 256, (x + y + seed) % 256))
		for y in range(h)
	)
	chunk = lambda t, d: struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xFFFFFFFF)  # noqa: E731
	return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)) + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b"")


def tus(c: Client, ticket, payload):
	t = {"Tus-Resumable": "1.0.0"}
	bearer, c.bearer = c.bearer, None
	st, h, _ = c.req("POST", BASE + "/transfer/uploads/", data=b"", headers={**t, "Upload-Length": str(len(payload)), "Cloudy-Upload-Ticket": ticket["ticket"]})
	ok1 = st == 201
	st2, _, _ = c.req(
		"PATCH", BASE + "/transfer/uploads/" + ticket["upload_id"], data=payload,
		headers={**t, "Cloudy-Upload-Token": h.get("Cloudy-Upload-Token", ""), "Content-Type": "application/offset+octet-stream", "Upload-Offset": "0"},
	)
	c.bearer = bearer
	return ok1 and st2 in (201, 204), (st, st2)


def absolute(url: str) -> str:
	return url if url.startswith("http") else BASE + url


def read_accounts(path: str) -> list[list[str]]:
	with open(path) as f:
		return [line.rstrip("\n").split("\t") for line in f if "\t" in line]
