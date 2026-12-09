"""HTTP entry point of the Cloudy API v1 (see cloudy_core.api.router)."""

import uuid
from urllib.parse import urlsplit

import frappe

from cloudy_core.api.router import get_router, problem

ROUTE_HEADER = "X-Cloudy-Api-Route"
# OAuth 2.0 token and revocation requests are form-encoded (RFC 6749, 7009). They carry no cookies
# and are bound to PKCE or to the token itself, so the JSON-only rule (a CSRF defence) is not needed.
FORM_ROUTES = frozenset({"oauth/token", "oauth/revoke"})
UNSAFE_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})


@frappe.whitelist(allow_guest=True, methods=["GET", "POST", "PUT", "PATCH", "DELETE"])
def dispatch(**_form):
	request = frappe.request
	request_id = uuid.uuid4().hex
	# Only the edge sets this header (and clears it on every other path).
	route_path = request.headers.get(ROUTE_HEADER)
	if not route_path:
		return problem(404, "not_found", "Not found", request_id=request_id)

	body = None
	if request.method in UNSAFE_METHODS:
		if not _same_origin(request):
			return problem(403, "origin_not_allowed", "Cross-origin request refused", request_id=request_id)
		if route_path in FORM_ROUTES and request.mimetype == "application/x-www-form-urlencoded":
			body = {key: request.form.get(key) for key in request.form}
		elif request.content_length or request.get_data(cache=True):
			# JSON only: a cross-site HTML form cannot send it without a CORS preflight.
			if not request.is_json:
				return problem(
					415,
					"unsupported_media_type",
					"Request body must be application/json",
					request_id=request_id,
				)
			body = request.get_json(silent=True)
			if body is None:
				return problem(400, "invalid_json", "Request body is not valid JSON", request_id=request_id)

	query = {key: request.args.get(key) for key in request.args}
	return get_router().handle(request.method, route_path, query, body, request_id)


def _same_origin(request) -> bool:
	"""Browsers send Origin on cross-site unsafe requests; native clients send none."""
	origin = request.headers.get("Origin")
	if not origin:
		return True
	return urlsplit(origin).netloc.lower() == (request.host or "").lower()
