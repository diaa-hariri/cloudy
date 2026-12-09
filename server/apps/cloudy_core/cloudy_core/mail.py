"""Outgoing account e-mail (invitations, verification, password reset, activation).

Delivery modes, from site config `cloudy_mail_mode`:
- "disabled" (default): nothing is sent. Admin-facing endpoints return the link instead.
- "capture": messages are kept in a short-lived Valkey list for development and tests. Refused when
  `cloudy_environment` is "production". No message ever leaves the server.
Real delivery (SMTP) is deliberately not implemented: it needs a separate approval.

Links put the token in the URL fragment, which browsers never send to a server, so tokens cannot
appear in any access log. The link base comes from site config `cloudy_public_url`, never from the
request's Host header (that would allow reset-link poisoning).
"""

from __future__ import annotations

import json

import frappe
from frappe.utils import now_datetime

OUTBOX_KEY = "cloudy:mail:outbox"
OUTBOX_LIMIT = 100
OUTBOX_TTL = 3600

TEMPLATES = {
	"invitation": (
		"You're invited to {server_name}",
		"{inviter} invited you to {server_name}.\n\nAccept the invitation: {link}\n\n"
		"The link expires {expires}. If you didn't expect this, ignore this message.",
	),
	"email_verification": (
		"Confirm your e-mail address for {server_name}",
		"Confirm your address to finish creating your {server_name} account: {link}\n\n"
		"The link expires {expires}. If you didn't ask for an account, ignore this message.",
	),
	"account_exists": (
		"Your {server_name} account",
		"Someone tried to create a {server_name} account with this address, which already has one.\n\n"
		"If it was you and you forgot your password, reset it here: {link}",
	),
	"password_reset": (
		"Reset your {server_name} password",
		"Reset your password: {link}\n\nThe link expires {expires} and works once. Resetting signs "
		"out all your devices. If you didn't ask for this, ignore this message.",
	),
	"account_activation": (
		"Your {server_name} account is ready",
		"An administrator created a {server_name} account for you. Choose your password: {link}\n\n"
		"The link expires {expires}.",
	),
}


def mode() -> str:
	value = frappe.conf.get("cloudy_mail_mode") or "disabled"
	if value == "capture" and frappe.conf.get("cloudy_environment") == "production":
		return "disabled"
	return value if value in ("capture", "disabled") else "disabled"


def link(page: str, token: str | None = None) -> str:
	base = (frappe.conf.get("cloudy_public_url") or "").rstrip("/")
	return f"{base}{page}" + (f"#token={token}" if token else "")


def send(recipient: str, template: str, **context) -> bool:
	"""Render and deliver one message. Returns True when the message was handed to a transport."""
	from cloudy_core.settings import get_settings

	subject, body = TEMPLATES[template]
	context.setdefault("server_name", get_settings().server_name)
	message = {
		"to": recipient,
		"template": template,
		"subject": subject.format(**context),
		"body": body.format(**context),
		"created": str(now_datetime()),
	}
	if mode() != "capture":
		return False
	key = frappe.cache.make_key(OUTBOX_KEY)
	pipe = frappe.cache.pipeline()
	pipe.lpush(key, json.dumps(message))
	pipe.ltrim(key, 0, OUTBOX_LIMIT - 1)
	pipe.expire(key, OUTBOX_TTL)
	pipe.execute()
	return True


def captured(recipient: str | None = None) -> list[dict]:
	"""Captured messages, newest first (capture mode only)."""
	if mode() != "capture":
		return []
	# Raw client calls throughout: Frappe's wrapper would prefix the key a second time.
	pipe = frappe.cache.pipeline()
	pipe.lrange(frappe.cache.make_key(OUTBOX_KEY), 0, -1)
	raw = pipe.execute()[0]
	messages = [json.loads(item) for item in raw]
	return [m for m in messages if recipient is None or m["to"] == recipient]


def clear_captured() -> None:
	frappe.cache.delete(frappe.cache.make_key(OUTBOX_KEY))
