"""Request metadata: client address and user agent."""

import frappe


def client_ip() -> str | None:
	request = getattr(frappe.local, "request", None)
	if request is None:
		return None
	# The edge overwrites X-Forwarded-For with the peer address, and the application port is
	# reachable only from the edge, so the header is trusted only where the site says so.
	if frappe.conf.get("cloudy_trust_forwarded_for"):
		forwarded = (request.headers.get("X-Forwarded-For") or "").split(",")[0].strip()
		if forwarded:
			return forwarded[:64]
	return (request.remote_addr or "")[:64] or None


def user_agent() -> str:
	request = getattr(frappe.local, "request", None)
	if request is None:
		return ""
	return (request.headers.get("User-Agent") or "")[:255]


def request_id() -> str | None:
	return getattr(frappe.local, "cloudy_request_id", None)
