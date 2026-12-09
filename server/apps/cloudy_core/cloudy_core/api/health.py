"""Health endpoints for the edge, HomePanel and deployment checks.

`live` answers as soon as the application process can serve a request. `ready` also verifies the
services Cloudy cannot work without. Both are public and reveal only check names and states.
"""

import frappe
from frappe.utils.background_jobs import get_redis_conn, get_workers

from cloudy_core.api.router import ApiRequest, ApiResponse, Route


def live(_request: ApiRequest):
	return {"status": "ok"}


def ready(_request: ApiRequest):
	checks = {
		"database": _check(_database),
		"cache": _check(_cache),
		"queue": _check(_queue),
		"workers": _check(_workers),
	}
	is_ready = all(state == "ok" for state in checks.values())
	return ApiResponse(
		{"status": "ready" if is_ready else "not_ready", "checks": checks}, 200 if is_ready else 503
	)


def _check(probe) -> str:
	try:
		return "ok" if probe() else "unavailable"
	except Exception:
		return "unavailable"


def _database() -> bool:
	return frappe.db.sql("select 1")[0][0] == 1


def _cache() -> bool:
	key = f"cloudy:health:{frappe.generate_hash(length=12)}"
	token = frappe.generate_hash(length=16)
	frappe.cache.set_value(key, token, expires_in_sec=30)
	try:
		return frappe.cache.get_value(key, use_local_cache=False) == token
	finally:
		frappe.cache.delete_value(key)


def _queue() -> bool:
	return bool(get_redis_conn().ping())


def _workers() -> bool:
	return len(get_workers()) > 0


ROUTES = (
	Route("GET", "health/live", live, access="guest", summary="Liveness: the application answers"),
	Route(
		"GET",
		"health/ready",
		ready,
		access="guest",
		summary="Readiness: database, cache, queue and workers (503 when any is unavailable)",
	),
)
