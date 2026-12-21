"""Integrated scanners (D-178): administration (administrators, two-factor as every admin route), the scanner
worker's sync (service-signed) and uploads with a scanner's own credential (header `X-Cloudy-Scanner`)."""

from __future__ import annotations

import frappe

from cloudy_core import ratelimit, scanners
from cloudy_core.api.router import ApiRequest, ApiResponse, Route
from cloudy_core.api.schema import obj, string

ID = {"type": "string", "pattern": r"[0-9a-f-]{36}", "minLength": 36, "maxLength": 36}
TLS_PIN = {"type": "string", "pattern": "^[0-9a-f]{64}$"}
SETTINGS = {
	"label": string(1, 80),
	"address": string(1, 255),
	"account": string(3, 140),
	"folder": string(1, 255),
	"resolution": {"type": "integer", "enum": list(scanners.RESOLUTIONS)},
	"color_mode": {"type": "string", "enum": list(scanners.COLOR_MODES)},
	"ocr_languages": string(3, 64),
	"naming": {"type": "string", "enum": list(scanners.NAMING)},
	"separation": {
		"type": "boolean"
	},  # separator sheets divide a feed into documents (D-200), off by default
	# Manual duplex with the QR control sheet (D-202), off by default; the second pass's calibrated order and turn
	"duplex": {"type": "boolean"},
	"duplex_order": {"type": "string", "enum": list(scanners.DUPLEX_ORDERS)},
	"duplex_rotation": {"type": "integer", "enum": list(scanners.DUPLEX_ROTATIONS)},
	"duplex_wait": {
		"type": "integer",
		"minimum": scanners.DUPLEX_WAIT[0],
		"maximum": scanners.DUPLEX_WAIT[1],
	},
}


def list_scanners(r: ApiRequest):
	return scanners.list_scanners()


def set_integration(r: ApiRequest):
	return scanners.set_integration(r.user, bool(r.body["enabled"]))


def create_scanner(r: ApiRequest):
	return ApiResponse(scanners.create(r.user, r.body), 201)


def update_scanner(r: ApiRequest):
	return scanners.update(r.user, r.params["id"], r.body)


def scanner_action(r: ApiRequest):
	return scanners.set_state(r.user, r.params["id"], r.params["action"], (r.body or {}).get("minutes"))


def rotate(r: ApiRequest):
	return scanners.rotate_credential(r.user, r.params["id"])


def remove_scanner(r: ApiRequest):
	scanners.remove(r.user, r.params["id"])
	return ApiResponse({}, 200)


def discover(r: ApiRequest):
	return ApiResponse(scanners.start_task("discover", r.body), 202)


def probe(r: ApiRequest):
	return ApiResponse(scanners.start_task("probe", r.body), 202)


def test_scan(r: ApiRequest):
	return ApiResponse(scanners.start_task("test", {}, r.params["id"]), 202)


def file_whole(r: ApiRequest):
	out = scanners.start_task("file_whole", {"batch": r.params["batch"]}, r.params["id"])
	scanners._audit(r.user, "scanner.feed_filed_whole", r.params["id"], feed=r.params["batch"])
	return ApiResponse(out, 202)


def duplex_session(r: ApiRequest):
	action = r.params["action"]
	if action not in scanners.DUPLEX_ACTIONS:
		raise scanners._invalid("action", "file, merge or discard")
	out = scanners.start_task(f"duplex_{action}", {"session": r.params["session"]}, r.params["id"])
	scanners._audit(r.user, f"scanner.duplex_{action}", r.params["id"], session=r.params["session"])
	return ApiResponse(out, 202)


def get_task(r: ApiRequest):
	return scanners.task(r.params["id"])


def worker_sync(r: ApiRequest):
	return scanners.sync(r.body)


def _scanner():
	header = frappe.get_request_header("X-Cloudy-Scanner")
	client = frappe.local.request.remote_addr if getattr(frappe.local, "request", None) else None
	ratelimit.hit("scanner-upload", client, 120, 60)
	return scanners.scanner_for_token(header)


def scanner_upload(r: ApiRequest):
	result = scanners.start_upload(_scanner(), r.body)
	return ApiResponse(result, 200 if result.get("status") == "completed" else 201)


def scanner_upload_result(r: ApiRequest):
	return scanners.upload_result(_scanner(), r.params["upload_id"])


def _admin(method, path, handler, summary, **kw):
	return Route(method, path, handler, access="admin", summary=summary, **kw)


ROUTES = (
	_admin(
		"GET",
		"admin/scanners",
		list_scanners,
		"Integrated scanners with their status and the service's health",
	),
	_admin(
		"PUT",
		"admin/scanner-integration",
		set_integration,
		"Turn the scanner integration on or off (off: no scanning, no discovery; settings are kept)",
		body=obj({"enabled": {"type": "boolean"}}, ("enabled",)),
	),
	_admin(
		"POST",
		"admin/scanners",
		create_scanner,
		"Set up a scanner (after a probe: its identity is checked before every scan)",
		body=obj(
			{**SETTINGS, "device_uuid": string(8, 64), "make_model": string(0, 140), "tls_sha256": TLS_PIN},
			("address", "device_uuid", "account"),
		),
		status=201,
		errors=("scanner_exists", "too_many_scanners"),
	),
	_admin(
		"PATCH",
		"admin/scanners/{id}",
		update_scanner,
		"Change a scanner's settings",
		body=obj({**SETTINGS, "tls_sha256": TLS_PIN}),
		errors=("not_found",),
	),
	_admin(
		"POST",
		"admin/scanners/{id}/{action}",
		scanner_action,
		"Pause (optionally for some minutes), resume, disable or enable automatic scanning",
		body=obj({"minutes": {"type": "integer", "minimum": 1, "maximum": scanners.MAX_PAUSE_MINUTES}}),
		errors=("not_found",),
	),
	_admin(
		"POST",
		"admin/scanners/{id}/credential",
		rotate,
		"Replace the scanner's credential (the old one stops working)",
	),
	_admin(
		"DELETE",
		"admin/scanners/{id}",
		remove_scanner,
		"Remove a scanner and revoke its credential",
		errors=("not_found",),
	),
	_admin(
		"POST",
		"admin/scanner-tasks/discover",
		discover,
		"Search a private network for eSCL scanners (result by task)",
		body=obj({"network": string(9, 18)}, ("network",)),
		status=202,
		errors=("scanner_worker_offline", "scanner_integration_off"),
	),
	_admin(
		"POST",
		"admin/scanner-tasks/probe",
		probe,
		"Read a scanner's capabilities and identity at an address (result by task)",
		body=obj({"address": string(1, 255)}, ("address",)),
		status=202,
		errors=("scanner_worker_offline", "scanner_integration_off"),
	),
	_admin(
		"POST",
		"admin/scanners/{id}/test",
		test_scan,
		"Scan what is in the feeder now (result by task)",
		status=202,
		errors=("scanner_worker_offline", "scanner_integration_off"),
	),
	_admin(
		"POST",
		"admin/scanners/{id}/feeds/{batch}/file-whole",
		file_whole,
		"File a feed that held only separator sheets as one document (result by task; D-200)",
		status=202,
		errors=("not_found", "scanner_worker_offline", "scanner_integration_off"),
	),
	_admin(
		"POST",
		"admin/scanners/{id}/duplex/{session}/{action}",
		duplex_session,
		"Decide a waiting or held duplex session: file each pass as its own document, assemble anyway, or discard"
		" both passes (result by task; D-202)",
		status=202,
		errors=("not_found", "scanner_worker_offline", "scanner_integration_off"),
	),
	_admin(
		"GET",
		"admin/scanner-tasks/{id}",
		get_task,
		"A discovery, probe or test scan task",
		errors=("not_found",),
	),
	Route(
		"POST",
		"internal/scanners/sync",
		worker_sync,
		access="service",
		summary="Scanner worker: statuses and task results in, configuration and tasks out",
		body=obj(
			{
				"worker": string(0, 64),
				"version": string(0, 32),
				"ocr_age": {"type": "integer", "minimum": 0},
				"reports": {
					"type": "array",
					"maxItems": 8,
					"items": {"type": "object", "additionalProperties": True},
				},
				"results": {
					"type": "array",
					"maxItems": 20,
					"items": {"type": "object", "additionalProperties": True},
				},
			}
		),
	),
	Route(
		"POST",
		"scanner/uploads",
		scanner_upload,
		access="guest",
		summary="A scanner (its own credential) starts the upload of one scanned PDF into its destination",
		body=obj(
			{
				"name": string(1, 255),
				"size": {"type": "integer", "minimum": 1},
				"sha256": {"type": "string", "pattern": "^[0-9a-f]{64}$"},
				"pages": {"type": "integer", "minimum": 1, "maximum": 1000},
				"ocr": {"type": "string", "enum": ["on-device", "none"]},
			},
			("name", "size", "sha256"),
		),
		status=201,
		errors=("authentication_required", "scanner_disabled"),
	),
	Route(
		"GET",
		"scanner/uploads/{upload_id}",
		scanner_upload_result,
		access="guest",
		summary="State and resulting file of a scanner's upload",
		errors=("authentication_required", "not_found"),
	),
)
