"""Lock-screen notifications for the native apps through Apple's push service (APNs), sent directly from this
server: no third-party relay (owner's decision of 2026-12-18, RELEASE-NEXT §6).

- Optional per installation: off unless site_config holds `cloudy_apns`:
    {"key_file": "/absolute/path/AuthKey_XXXX.p8", "key_id": "...", "team_id": "...",
     "topic": "<the app's bundle id>", "environment": "development" | "production"}
  The `.p8` key is Cloudy-specific and restricted to the app's bundle ID. It lives outside Git, outside the app
  and outside the distributed server package; only its path is configured. Discovery then lists the `push`
  feature and the app offers lock-screen alerts.
- Optional per device: the app registers its APNs token (`POST devices/current/push`) only when the person turns
  lock-screen alerts on, and removes it when they turn them off or sign out. Revoking a device removes it.
- Respects the notification preferences: a push is sent only for a notification that was created (its category
  is on), after the transaction commits, in a background job.
- Privacy: the payload names the kind of event only. The visible title is the app's own localized string for
  that kind (`title-loc-key`); no names, file names, counts of personal content, places or pictures leave the
  server. `link` is an in-app path the app opens (DeepLink), `id` the notification. Device tokens and the key
  are never logged.
- APNs answers: 410 or BadDeviceToken / DeviceTokenNotForTopic remove the token; ExpiredProviderToken renews
  the signing token once; other failures are counted and logged without the token.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import time

import frappe
from frappe.utils import now_datetime

DOCTYPE = "Cloudy Push Token"
ENVIRONMENTS = ("development", "production")
HOSTS = {"development": "https://api.sandbox.push.apple.com", "production": "https://api.push.apple.com"}
TOKEN = re.compile(r"^[0-9a-f]{64,200}$")
JWT_SECONDS = 45 * 60  # Apple accepts a provider token for one hour and refuses renewals under 20 minutes
TIMEOUT = 10
_DEAD = frozenset({"BadDeviceToken", "DeviceTokenNotForTopic", "Unregistered"})

# --- configuration -------------------------------------------------------------------------------------


def config() -> dict | None:
	"""The APNs settings, or None when push is not set up (or the key file is missing)."""
	raw = frappe.conf.get("cloudy_apns")
	if not isinstance(raw, dict):
		return None
	conf = {k: raw.get(k) for k in ("key_file", "key_id", "team_id", "topic", "environment", "url")}
	if not all(isinstance(conf[k], str) and conf[k] for k in ("key_file", "key_id", "team_id", "topic")):
		return None
	if conf["environment"] not in ENVIRONMENTS:
		return None
	if not os.path.isabs(conf["key_file"]) or not os.path.isfile(conf["key_file"]):
		return None
	return conf


def enabled() -> bool:
	return config() is not None


# --- device tokens -------------------------------------------------------------------------------------


def register(user: str, device: str, token: str, environment: str) -> bool:
	"""Stores (or replaces) the APNs token of a native app device. False for an invalid token."""
	token = (token or "").strip().lower()
	if not TOKEN.match(token) or environment not in ENVIRONMENTS:
		return False
	name = frappe.db.get_value(DOCTYPE, {"device": device}, "name")
	values = {"user": user, "token": token, "environment": environment, "failures": 0}
	if name:
		frappe.db.set_value(DOCTYPE, name, values, update_modified=True)
	else:
		# A token belongs to one installation: another device row holding it (a reinstall) gives it up.
		frappe.db.delete(DOCTYPE, {"token": token})
		frappe.get_doc({"doctype": DOCTYPE, "device": device, **values}).insert(ignore_permissions=True)
	return True


def unregister(device: str) -> None:
	frappe.db.delete(DOCTYPE, {"device": device})


def registered(device: str) -> bool:
	return bool(frappe.db.exists(DOCTYPE, {"device": device}))


def delete_all_for(user: str) -> None:
	frappe.db.delete(DOCTYPE, {"user": user})


# --- sending -------------------------------------------------------------------------------------------


def queue(user: str, notification: str, kind: str, category: str, link: str | None, group_key: str | None):
	"""Called by notifications.notify after a notification was created or updated: one background job,
	after the commit, only when push is set up and the user has a registered device."""
	if not enabled() or not frappe.db.exists(DOCTYPE, {"user": user}):
		return
	frappe.enqueue(
		"cloudy_core.push.send",
		queue="short",
		enqueue_after_commit=True,
		user=user,
		notification=notification,
		kind=kind,
		category=category,
		link=link,
		group_key=group_key,
	)


def payload(notification: str, kind: str, category: str, link: str | None) -> dict:
	"""The privacy-safe body: the kind's localized title in the app, nothing personal."""
	key = "push." + kind.replace(".", "_")
	body = {
		"aps": {
			"alert": {"title-loc-key": key, "loc-key": "push.body"},
			"sound": "default",
			"thread-id": category,
			"interruption-level": "time-sensitive" if category == "security" else "active",
		},
		"kind": kind,
		"id": notification,
	}
	if link and link.startswith("/") and not link.startswith("//"):
		body["link"] = link
	return body


def send(
	user: str,
	notification: str,
	kind: str,
	category: str,
	link: str | None,
	group_key: str | None,
	transport=None,
) -> dict:
	"""Sends one notification to every registered device of `user`. Returns counts (sent, removed, failed)."""
	conf = config()
	result = {"sent": 0, "removed": 0, "failed": 0}
	if conf is None:
		return result
	rows = frappe.get_all(DOCTYPE, filters={"user": user}, fields=["name", "token", "environment"])
	if not rows:
		return result
	import httpx

	body = json.dumps(payload(notification, kind, category, link), separators=(",", ":")).encode()
	collapse = hashlib.sha256((group_key or notification).encode()).hexdigest()[:32]
	with httpx.Client(http2=transport is None, timeout=TIMEOUT, transport=transport) as client:
		for row in rows:
			outcome = _post(client, conf, row, body, collapse, category)
			result[outcome] += 1
	frappe.db.commit()
	return result


def _post(client, conf: dict, row, body: bytes, collapse: str, category: str) -> str:
	base = conf.get("url") or HOSTS[row.environment]
	headers = {
		"apns-topic": conf["topic"],
		"apns-push-type": "alert",
		"apns-priority": "10" if category == "security" else "5",
		"apns-collapse-id": collapse,
		"apns-expiration": str(int(time.time()) + 24 * 3600),
	}
	for attempt in (1, 2):
		headers["authorization"] = f"bearer {_provider_token(conf, renew=attempt == 2)}"
		try:
			response = client.post(f"{base}/3/device/{row.token}", content=body, headers=headers)
		except Exception as error:  # network: counted, retried with the next notification
			frappe.logger("cloudy").warning(f"push: APNs unreachable ({type(error).__name__})")
			_failed(row.name)
			return "failed"
		if response.status_code == 200:
			frappe.db.set_value(
				DOCTYPE, row.name, {"last_sent_at": now_datetime(), "failures": 0}, update_modified=False
			)
			return "sent"
		reason = _reason(response)
		if reason == "ExpiredProviderToken" and attempt == 1:
			continue
		if response.status_code == 410 or reason in _DEAD:
			frappe.db.delete(DOCTYPE, {"name": row.name})
			return "removed"
		frappe.logger("cloudy").warning(f"push: APNs refused ({response.status_code} {reason})")
		_failed(row.name)
		return "failed"
	return "failed"


def _reason(response) -> str:
	try:
		return str(response.json().get("reason") or "")[:60]
	except Exception:
		return ""


def _failed(name: str) -> None:
	frappe.db.sql(f"update `tab{DOCTYPE}` set failures = failures + 1 where name = %s", (name,))


def _provider_token(conf: dict, renew: bool = False) -> str:
	"""The ES256 JWT APNs expects, shared by the workers through the cache and reused for 45 minutes (Apple
	refuses tokens renewed more often than every 20 minutes)."""
	import jwt

	cache_key = f"cloudy:apns-jwt:{conf['team_id']}:{conf['key_id']}"
	cache = frappe.cache()
	if not renew and (cached := cache.get_value(cache_key)):
		return cached
	with open(conf["key_file"], "rb") as handle:
		key = handle.read()
	token = jwt.encode(
		{"iss": conf["team_id"], "iat": int(time.time())},
		key,
		algorithm="ES256",
		headers={"kid": conf["key_id"]},
	)
	cache.set_value(cache_key, token, expires_in_sec=JWT_SECONDS)
	return token
