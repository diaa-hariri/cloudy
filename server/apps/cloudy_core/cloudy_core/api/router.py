"""Cloudy API v1 router.

The edge rewrites /api/cloudy/v1/<route> to the whitelisted `cloudy_core.api.v1.dispatch` method and
passes <route> in the X-Cloudy-Api-Route header. The router matches (HTTP method, route) against the
routes every installed Cloudy app registers through the `cloudy_api_routes` hook, enforces the route's
access level and app access, validates the request against the route's schema, and renders every
error as RFC 9457 problem+json with a stable `code`.

Security defaults: a route requires a signed-in user unless it explicitly declares otherwise, and
any failure rolls back the transaction before the error response is produced. Audit events queued
while handling a request are written even when the request fails.
"""

from __future__ import annotations

import datetime
import json
import re
import time
import uuid
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any, Literal

import frappe
from frappe.utils.response import json_handler
from werkzeug.wrappers import Response

from cloudy_core.api.schema import SchemaError, coerce_query, validate

Access = Literal["guest", "user", "admin", "service"]

METHODS = frozenset({"GET", "POST", "PUT", "PATCH", "DELETE"})
ADMIN_ROLES = frozenset({"System Manager", "Cloudy Admin"})
PROBLEM_TYPE_BASE = "https://cloudy.invalid/problems/"

# One path segment: unreserved URL characters only. "{name}" declares a parameter.
_SEGMENT = re.compile(r"^[A-Za-z0-9_~-][A-Za-z0-9._~-]*$")
_PARAM = re.compile(r"^\{([a-z_][a-z0-9_]*)\}$")


class ApiError(Exception):
	"""An expected failure, rendered as problem+json with the given status and code."""

	def __init__(
		self,
		status: int,
		code: str,
		title: str,
		detail: str | None = None,
		headers: Mapping[str, str] | None = None,
		**extra: Any,
	):
		super().__init__(detail or title)
		self.status = status
		self.code = code
		self.title = title
		self.detail = detail
		self.headers = dict(headers or {})
		self.extra = extra


@dataclass(frozen=True)
class ApiResponse:
	"""A successful response with an explicit status or extra headers."""

	body: Any = None
	status: int = 200
	headers: Mapping[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class ApiRequest:
	method: str
	route: str
	params: Mapping[str, str]
	query: Mapping[str, Any]
	body: Any
	user: str
	request_id: str


Handler = Callable[[ApiRequest], Any]


@dataclass(frozen=True)
class Route:
	method: str
	path: str
	handler: Handler
	access: Access = "user"
	# Documentation and validation metadata (also used to build the OpenAPI document).
	summary: str = ""
	body: dict | None = None
	query: dict | None = None
	app: str | None = None
	status: int = 200
	errors: tuple[str, ...] = ()
	# JSON Schema of the success body, for the OpenAPI document (None: untyped JSON).
	response: dict | None = None

	def __post_init__(self):
		if self.method not in METHODS:
			raise ValueError(f"unsupported HTTP method {self.method!r}")
		if self.access not in ("guest", "user", "admin", "service"):
			raise ValueError(f"unknown access level {self.access!r}")
		segments = self.path.split("/")
		if not self.path or any(not (_SEGMENT.match(s) or _PARAM.match(s)) for s in segments):
			raise ValueError(f"invalid route path {self.path!r}")
		if self.body is not None and self.method in ("GET", "DELETE"):
			raise ValueError(f"{self.method} {self.path} cannot declare a request body")

	@property
	def segments(self) -> tuple[str, ...]:
		return tuple(self.path.split("/"))


def problem(
	status: int,
	code: str,
	title: str,
	detail: str | None = None,
	request_id: str | None = None,
	headers: Mapping[str, str] | None = None,
	**extra: Any,
) -> Response:
	body = {"type": PROBLEM_TYPE_BASE + code, "title": title, "status": status, "code": code}
	if detail:
		body["detail"] = detail
	if request_id:
		body["request_id"] = request_id
	body.update(extra)
	return _response(body, status, "application/problem+json", request_id, headers)


def _json_default(value: Any):
	# Datetimes carry their offset (see cloudy_core.timeutil); everything else as Frappe renders it.
	if isinstance(value, datetime.datetime):
		from cloudy_core.timeutil import to_iso

		return to_iso(value)
	return json_handler(value)


def _response(
	body: Any,
	status: int,
	mimetype: str,
	request_id: str | None,
	headers: Mapping[str, str] | None = None,
) -> Response:
	payload = "" if body is None else json.dumps(body, default=_json_default, separators=(",", ":"))
	response = Response(payload, status=status, mimetype=mimetype)
	response.headers["Cache-Control"] = "no-store"
	if request_id:
		response.headers["X-Request-Id"] = request_id
	for key, value in (headers or {}).items():
		response.headers[key] = value
	return response


class Router:
	def __init__(self, routes: Iterable[Route]):
		self._routes: list[Route] = []
		seen: set[tuple[str, tuple[str, ...]]] = set()
		for route in routes:
			# Two routes that differ only in parameter names would be ambiguous.
			shape = (route.method, tuple("{}" if _PARAM.match(s) else s for s in route.segments))
			if shape in seen:
				raise ValueError(f"duplicate route {route.method} {route.path}")
			seen.add(shape)
			self._routes.append(route)

	@property
	def routes(self) -> tuple[Route, ...]:
		return tuple(self._routes)

	def match(self, method: str, route_path: str) -> tuple[Route, dict[str, str]]:
		segments = _split(route_path)
		allowed: set[str] = set()
		candidates: list[tuple[int, Route, dict[str, str]]] = []
		for route in self._routes:
			params = _match_segments(route.segments, segments)
			if params is None:
				continue
			if route.method == method:
				# A literal segment wins over a parameter ("auth/recovery/check" over "{id}").
				candidates.append((len(params), route, params))
			allowed.add(route.method)
		if candidates:
			_, route, params = min(candidates, key=lambda item: item[0])
			return route, params
		if allowed:
			raise ApiError(
				405,
				"method_not_allowed",
				"Method not allowed",
				headers={"Allow": ", ".join(sorted(allowed))},
			)
		raise ApiError(404, "not_found", "Not found")

	def handle(
		self,
		method: str,
		route_path: str,
		query: Mapping[str, str] | None = None,
		body: Any = None,
		request_id: str | None = None,
	) -> Response:
		from cloudy_core import audit

		request_id = request_id or uuid.uuid4().hex
		frappe.local.cloudy_request_id = request_id
		try:
			route, params = self.match(method, route_path)
			user = _authorize(route)
			parsed_query = coerce_query(route.query, dict(query or {})) if route.query else dict(query or {})
			if route.body is not None:
				validate(route.body, {} if body is None else body)
			request = ApiRequest(method, route.path, params, parsed_query, body, user, request_id)
			result = _run(route.handler, request)
			audit.flush()
		except Exception as e:
			frappe.db.rollback()
			response = self._error_response(e, method, route_path, request_id)
			# Failed requests keep their audit trail; nothing else from the transaction survives.
			if audit.flush():
				frappe.db.commit()
			return response

		if isinstance(result, ApiResponse):
			return _response(result.body, result.status, "application/json", request_id, result.headers)
		return _response(result, 200, "application/json", request_id)

	@staticmethod
	def _error_response(error: Exception, method: str, route_path: str, request_id: str) -> Response:
		if isinstance(error, ApiError):
			return problem(
				error.status, error.code, error.title, error.detail, request_id, error.headers, **error.extra
			)
		if isinstance(error, SchemaError):
			return problem(400, "validation_error", "Invalid request", None, request_id, errors=error.errors)
		if isinstance(error, frappe.DoesNotExistError):
			return problem(404, "not_found", "Not found", request_id=request_id)
		if isinstance(error, frappe.PermissionError):
			return problem(403, "forbidden", "Forbidden", request_id=request_id)
		if isinstance(error, frappe.DuplicateEntryError) or frappe.db.is_unique_key_violation(error):
			return problem(409, "conflict", "Conflict", request_id=request_id)
		if isinstance(error, frappe.ValidationError):
			return problem(400, "validation_error", "Invalid request", _plain_message(error), request_id)
		# Details go to the Error Log only (traceback without local variables, which could hold
		# credentials); the client sees the request id to quote.
		frappe.log_error(
			title=f"Cloudy API {method} /{route_path} [{request_id}]",
			message=frappe.get_traceback(with_context=False),
		)
		frappe.db.commit()
		return problem(500, "internal_error", "Internal server error", request_id=request_id)


def _split(route_path: str) -> tuple[str, ...]:
	path = route_path.strip("/")
	if not path:
		return ()
	segments = tuple(path.split("/"))
	# Reject empty, dot and dot-dot segments outright instead of normalising them.
	if any(not _SEGMENT.match(s) or s in (".", "..") for s in segments):
		return ("\0",)
	return segments


def _match_segments(pattern: tuple[str, ...], segments: tuple[str, ...]) -> dict[str, str] | None:
	if len(pattern) != len(segments):
		return None
	params: dict[str, str] = {}
	for expected, actual in zip(pattern, segments, strict=True):
		param = _PARAM.match(expected)
		if param:
			params[param.group(1)] = actual
		elif expected != actual:
			return None
	return params


def _authorize(route: Route) -> str:
	user = frappe.session.user
	if route.access == "service":
		# Internal routes: only the transfer service (HMAC over the request); never a user session.
		from cloudy_core.storage.signing import verify_service_request

		verify_service_request(getattr(frappe.local, "request", None))
		return "Guest"
	if route.access == "guest":
		return user
	if not user or user == "Guest":
		raise ApiError(401, "authentication_required", "Authentication required")
	roles = frappe.get_roles(user)
	if route.access == "admin":
		if not ADMIN_ROLES.intersection(roles):
			raise ApiError(403, "forbidden", "Forbidden")
		if admin_needs_two_factor(user):
			raise ApiError(403, "two_factor_required", "Administrators must enable two-factor authentication")
	if route.app:
		from cloudy_core.apps import app_role, enabled

		# Turned off in Settings > Applications (D-189): refused for everyone, with a code the clients use to
		# show the "app turned off" screen. Checked before the role, so everyone gets the same answer.
		if not enabled(route.app):
			raise ApiError(403, "app_disabled", "This app is turned off on this server", app=route.app)
		if app_role(route.app) not in roles:
			raise ApiError(403, "app_access_denied", "No access to this app", app=route.app)
	return user


def admin_needs_two_factor(user: str) -> bool:
	"""Administrator privileges are withheld until the administrator has enrolled 2FA (when required)."""
	from cloudy_core.identity import twofactor
	from cloudy_core.settings import get_settings

	return bool(get_settings().get("admin_two_factor_required")) and not twofactor.is_enabled(user)


def is_admin(user: str) -> bool:
	return bool(user) and user != "Guest" and bool(ADMIN_ROLES.intersection(frappe.get_roles(user)))


def _plain_message(error: Exception) -> str | None:
	message = error.args[0] if error.args else None
	return frappe.utils.strip_html(str(message)) if message else None


def load_routes() -> list[Route]:
	"""Collect the routes of every installed app from the `cloudy_api_routes` hook."""
	routes: list[Route] = []
	for dotted in frappe.get_hooks("cloudy_api_routes"):
		for route in frappe.get_attr(dotted):
			if not isinstance(route, Route):
				raise TypeError(f"{dotted} contains {route!r}, not a Route")
			routes.append(route)
	return routes


def get_router() -> Router:
	return Router(load_routes())


CONFLICT_ATTEMPTS = 3


def _run(handler, request):
	"""Run a handler; when another transaction changed a row it reads (MariaDB's snapshot conflict, 1020)
	or a deadlock ends it, roll back and run the whole request again: everything it wrote is undone, so
	the retry sees a fresh snapshot (workers update asset rows while people use the app)."""
	from cloudy_core import audit

	for attempt in range(CONFLICT_ATTEMPTS):
		try:
			return handler(request)
		except frappe.QueryDeadlockError:
			if attempt == CONFLICT_ATTEMPTS - 1:
				raise
			frappe.db.rollback()
			audit.discard()
			time.sleep(0.05 * (attempt + 1))
	return None
