"""Structured security audit events (DocType "Cloudy Audit Event").

Events are queued during a request and written by the router (or the caller) with `flush()`, so
that a failed request, whose transaction is rolled back, still leaves its audit trail. Details are
redacted by key name and size-limited: passwords, tokens, cookies, session ids, OTP codes and
authorization headers never reach the table.
"""

from __future__ import annotations

import json
import re
from typing import Any

import frappe

from cloudy_core import net

OUTCOMES = ("success", "failure", "denied")
REDACTED = "[redacted]"
_SENSITIVE_KEY = re.compile(
	r"pass|pwd|token|secret|cookie|authori[sz]ation|otp|^code$|sid|csrf|api_?key|session_?hash|challenge",
	re.IGNORECASE,
)
_MAX_STRING = 300
_MAX_ITEMS = 50


def redact(value: Any, depth: int = 0) -> Any:
	if depth > 4:
		return "[truncated]"
	if isinstance(value, dict):
		return {
			str(k)[:64]: (REDACTED if _SENSITIVE_KEY.search(str(k)) else redact(v, depth + 1))
			for k, v in list(value.items())[:_MAX_ITEMS]
		}
	if isinstance(value, list | tuple | set):
		return [redact(v, depth + 1) for v in list(value)[:_MAX_ITEMS]]
	if isinstance(value, str):
		return value[:_MAX_STRING]
	if value is None or isinstance(value, bool | int | float):
		return value
	return str(value)[:_MAX_STRING]


def record(
	event: str,
	outcome: str = "success",
	actor: str | None = None,
	subject: str | None = None,
	**details: Any,
) -> None:
	if outcome not in OUTCOMES:
		raise ValueError(f"unknown audit outcome {outcome!r}")
	if actor is None:
		session = getattr(frappe.local, "session", None)
		actor = session.user if session and session.get("user") else "Guest"
	queue = getattr(frappe.local, "cloudy_audit_queue", None)
	if queue is None:
		queue = frappe.local.cloudy_audit_queue = []
	queue.append(
		{
			"doctype": "Cloudy Audit Event",
			"event": event[:80],
			"outcome": outcome,
			"actor": (actor or "")[:140],
			"subject": (subject or "")[:140] or None,
			"ip": net.client_ip(),
			"user_agent": net.user_agent() or None,
			"request_id": net.request_id(),
			"details": json.dumps(redact(details), sort_keys=True, default=str) if details else None,
		}
	)


def flush() -> int:
	"""Insert queued events into the current transaction. Returns how many were written."""
	queue = getattr(frappe.local, "cloudy_audit_queue", None) or []
	frappe.local.cloudy_audit_queue = []
	for item in queue:
		frappe.get_doc(item).insert(ignore_permissions=True)
	return len(queue)


def discard() -> None:
	frappe.local.cloudy_audit_queue = []
