"""Time-based one-time passwords (RFC 6238), stored the way Frappe stores its own OTP secrets.

The confirmed secret lives encrypted in Frappe's 2FA defaults (`<user>_otpsecret`), so Frappe's own
tooling recognises it. Enrollment keeps a pending secret for ten minutes until the user proves
possession with a valid code. Each accepted code can be used only once (replay protection per
30-second step). Sign-in challenges are random, stored hashed with a short lifetime and a bounded
number of attempts.
"""

from __future__ import annotations

import hmac
import json
import re
import time

import frappe
import pyotp
from frappe.twofactor import clear_default, get_default, set_default, two_factor_is_enabled
from frappe.utils.password import decrypt, encrypt

from cloudy_core.identity import tokens

ISSUER_FALLBACK = "Cloudy"
STEP = 30
PENDING_TTL = 600
CHALLENGE_TTL = 300
CHALLENGE_ATTEMPTS = 5
CODE = re.compile(r"^\d{6}$")


def is_enabled(user: str) -> bool:
	from cloudy_core.identity.accounts import get_account

	account = get_account(user, create=False)
	return bool(account and account.two_factor_enabled)


def required_by_frappe_policy(user: str) -> bool:
	"""Frappe's System Settings / role-based 2FA policy also applies to Cloudy sign-in."""
	return bool(two_factor_is_enabled(user))


def _secret(user: str) -> str | None:
	stored = get_default(user + "_otpsecret")
	return decrypt(stored, key=f"{user}.otpsecret") if stored else None


def _cache_key(name: str) -> bytes:
	return frappe.cache.make_key(f"cloudy:2fa:{name}")


def begin_enrollment(user: str, issuer: str) -> dict:
	secret = pyotp.random_base32()
	frappe.cache.set(_cache_key(f"pending:{tokens.hash_token(user)}"), encrypt(secret), ex=PENDING_TTL)
	uri = pyotp.TOTP(secret).provisioning_uri(name=user, issuer_name=issuer or ISSUER_FALLBACK)
	return {"secret": secret, "otpauth_uri": uri, "expires_in": PENDING_TTL}


def confirm_enrollment(user: str, code) -> bool:
	key = _cache_key(f"pending:{tokens.hash_token(user)}")
	stored = frappe.cache.get(key)
	if not stored:
		return False
	secret = decrypt(stored.decode() if isinstance(stored, bytes) else stored)
	if not _verify(user, secret, code):
		return False
	frappe.cache.delete(key)
	set_default(user + "_otpsecret", encrypt(secret))
	set_default(user + "_otplogin", 1)
	_set_flag(user, True)
	return True


def disable(user: str) -> None:
	clear_default(user + "_otpsecret")
	clear_default(user + "_otplogin")
	_set_flag(user, False)


def _set_flag(user: str, enabled: bool) -> None:
	from cloudy_core.identity.accounts import get_account

	account = get_account(user)
	frappe.db.set_value("Cloudy Account", account.name, "two_factor_enabled", int(enabled))


def verify(user: str, code) -> bool:
	secret = _secret(user)
	return bool(secret) and _verify(user, secret, code)


def _verify(user: str, secret: str, code) -> bool:
	if not isinstance(code, str) or not CODE.match(code):
		return False
	totp = pyotp.TOTP(secret)
	now = time.time()
	for offset in (0, -1, 1):
		at = now + offset * STEP
		if hmac.compare_digest(totp.at(at), code):
			step = int(at // STEP)
			# Atomically claim this step: a code is accepted at most once.
			marker = _cache_key(f"used:{tokens.hash_token(user + ':' + secret)}:{step}")
			return bool(frappe.cache.set(marker, 1, ex=STEP * 4, nx=True))
	return False


# Sign-in challenges (password verified, second factor pending).
def create_challenge(user: str, context: dict) -> str:
	raw = tokens.new_token()
	data = {"user": user, "context": context, "attempts": 0}
	frappe.cache.set(_cache_key(f"challenge:{tokens.hash_token(raw)}"), json.dumps(data), ex=CHALLENGE_TTL)
	return raw


def read_challenge(raw) -> dict | None:
	if not tokens.well_formed(raw):
		return None
	value = frappe.cache.get(_cache_key(f"challenge:{tokens.hash_token(raw)}"))
	return json.loads(value) if value else None


def record_failed_attempt(raw: str, data: dict) -> int:
	key = _cache_key(f"challenge:{tokens.hash_token(raw)}")
	data["attempts"] += 1
	if data["attempts"] >= CHALLENGE_ATTEMPTS:
		frappe.cache.delete(key)
	else:
		frappe.cache.set(key, json.dumps(data), xx=True, keepttl=True)
	return CHALLENGE_ATTEMPTS - data["attempts"]


def consume_challenge(raw: str) -> bool:
	"""Delete the challenge; only the request that actually deleted it may complete sign-in."""
	return bool(frappe.cache.delete(_cache_key(f"challenge:{tokens.hash_token(raw)}")))
