"""OpenAPI 3.1 description generated from the registered routes and their schemas."""

from __future__ import annotations

import re

import cloudy_core
from cloudy_core.api.router import PROBLEM_TYPE_BASE, get_router

STATUS_TEXT = {200: "OK", 201: "Created", 202: "Accepted", 204: "No content"}
COMMON_ERRORS = {
	"guest": (),
	"user": ("authentication_required", "session_ended", "csrf_token_invalid"),
	"admin": ("authentication_required", "session_ended", "csrf_token_invalid", "forbidden"),
}


def build() -> dict:
	paths: dict = {}
	for route in sorted(get_router().routes, key=lambda r: (r.path, r.method)):
		if route.access == "service":
			continue  # internal API of the transfer service: not part of the public description
		path = "/" + route.path
		item = paths.setdefault(path, {})
		params = re.findall(r"\{([a-z_]+)\}", route.path)
		operation: dict = {
			"operationId": f"{route.method.lower()}_{re.sub(r'[^a-z0-9]+', '_', route.path.lower()).strip('_')}",
			"summary": route.summary,
			"tags": [route.path.split("/")[0]],
			"x-cloudy-access": route.access,
			"responses": {
				str(route.status): {"description": STATUS_TEXT.get(route.status, "OK")}
				if route.status == 204
				else {
					"description": STATUS_TEXT.get(route.status, "OK"),
					"content": {"application/json": {"schema": route.response} if route.response else {}},
				}
			},
		}
		if route.app:
			operation["x-cloudy-app"] = route.app
		if route.access != "guest":
			# Browsers: session cookie (CSRF token on changes). Native apps: OAuth access token.
			operation["security"] = [{"session": [], "csrf": []}, {"bearer": []}]
		else:
			operation["security"] = [{}]
		if params:
			operation["parameters"] = [
				{"name": p, "in": "path", "required": True, "schema": {"type": "string"}} for p in params
			]
		if route.query:
			operation.setdefault("parameters", []).extend(
				{
					"name": name,
					"in": "query",
					"required": name in route.query.get("required", ()),
					"schema": spec,
				}
				for name, spec in route.query["properties"].items()
			)
		if route.body is not None:
			operation["requestBody"] = {
				"required": bool(route.body.get("required")),
				"content": {"application/json": {"schema": route.body}},
			}
		codes = sorted(
			set(COMMON_ERRORS[route.access])
			| set(route.errors)
			| ({"app_access_denied"} if route.app else set())
		)
		if codes:
			operation["x-cloudy-error-codes"] = codes
		operation["responses"]["default"] = {
			"description": "Error (problem+json with a stable `code`)",
			"content": {"application/problem+json": {"schema": {"$ref": "#/components/schemas/Problem"}}},
		}
		item[route.method.lower()] = operation
	return {
		"openapi": "3.1.0",
		"info": {"title": "Cloudy API", "version": cloudy_core.__version__},
		"servers": [{"url": "/api/cloudy/v1"}],
		"paths": paths,
		"components": {
			"securitySchemes": {
				"session": {"type": "apiKey", "in": "cookie", "name": "sid"},
				"csrf": {
					"type": "apiKey",
					"in": "header",
					"name": "X-Frappe-CSRF-Token",
					"description": "Required on POST, PUT, PATCH and DELETE; value from GET /session.",
				},
				"bearer": {
					"type": "http",
					"scheme": "bearer",
					"description": "Native apps: an OAuth access token (`cat_…`) from oauth/token (authorization "
					"code with PKCE, see discovery). No CSRF token is needed.",
				},
			},
			"schemas": {
				"Problem": {
					"type": "object",
					"required": ["type", "title", "status", "code"],
					"properties": {
						"type": {"type": "string", "description": PROBLEM_TYPE_BASE + "<code>"},
						"title": {"type": "string"},
						"status": {"type": "integer"},
						"code": {"type": "string"},
						"detail": {"type": "string"},
						"request_id": {"type": "string"},
						"errors": {"type": "array", "items": {"type": "object"}},
					},
				}
			},
		},
	}


# The transfer service (Go) serves these at the site root, outside /api/cloudy/v1 (its own document: the API has
# routes of the same shape, such as GET transfer/uploads/{id}). Uploads follow tus 1.0.0
# (creation, core and termination; no concatenation, no deferred length): a ticket from lens/uploads or
# drive/uploads opens one, the upload token returned with it authorises each later request.
_PROBLEM = {
	"description": "Error (problem+json with a stable `code`)",
	"content": {"application/problem+json": {"schema": {"$ref": "#/components/schemas/Problem"}}},
}


def _header(name: str, description: str, required: bool = True, schema: dict | None = None) -> dict:
	return {
		"name": name,
		"in": "header",
		"required": required,
		"description": description,
		"schema": schema or {"type": "string"},
	}


_TUS = _header("Tus-Resumable", "Always 1.0.0", schema={"const": "1.0.0"})
_UPLOAD_TOKEN = _header("Cloudy-Upload-Token", "The upload token returned when the upload was opened")
_RESULT_HEADERS = {
	"Upload-Offset": {"schema": {"type": "integer"}},
	"Cloudy-Ref-Id": {"description": "Set once the upload is committed", "schema": {"type": "string"}},
	"Cloudy-Blob-Sha256": {"description": "Set once the upload is committed", "schema": {"type": "string"}},
}
_UPLOAD_ID = {"name": "id", "in": "path", "required": True, "schema": {"type": "string"}}


def _signed_get(kind: str, summary: str) -> dict:
	return {
		"get": {
			"operationId": f"get_transfer_{kind}",
			"summary": summary,
			"tags": ["transfer"],
			"x-cloudy-access": "signed",
			"security": [{}],
			"parameters": [
				{
					"name": "token",
					"in": "path",
					"required": True,
					"description": "Signed, expiring token from the Cloudy API",
					"schema": {"type": "string"},
				},
				_header("Range", "Byte ranges (206 Partial Content)", required=False),
			],
			"responses": {
				"200": {"description": "The file", "content": {"application/octet-stream": {}}},
				"206": {"description": "The requested ranges"},
				"default": _PROBLEM,
			},
		}
	}


TRANSFER_PATHS = {
	"/transfer/uploads/": {
		"post": {
			"operationId": "post_transfer_uploads",
			"summary": "Open a tus upload with a ticket from lens/uploads or drive/uploads",
			"tags": ["transfer"],
			"x-cloudy-access": "ticket",
			"security": [{}],
			"parameters": [
				_TUS,
				_header("Cloudy-Upload-Ticket", "Single-use ticket from the Cloudy API"),
				_header("Upload-Length", "Total size in bytes", schema={"type": "integer", "minimum": 0}),
			],
			"responses": {
				"201": {
					"description": "Created; Location is the upload's URL",
					"headers": {"Location": {"schema": {"type": "string"}}},
				},
				"default": _PROBLEM,
			},
		},
		"options": {
			"operationId": "options_transfer_uploads",
			"summary": "tus capabilities",
			"tags": ["transfer"],
			"x-cloudy-access": "guest",
			"security": [{}],
			"responses": {"204": {"description": "Tus-Version, Tus-Extension, Tus-Max-Size headers"}},
		},
	},
	"/transfer/uploads/{id}": {
		"parameters": [_UPLOAD_ID, _UPLOAD_TOKEN],
		"head": {
			"operationId": "head_transfer_upload",
			"summary": "Upload offset, or the result of a committed upload",
			"tags": ["transfer"],
			"x-cloudy-access": "upload_token",
			"security": [{}],
			"parameters": [_TUS],
			"responses": {"200": {"description": "Offset", "headers": _RESULT_HEADERS}, "default": _PROBLEM},
		},
		"patch": {
			"operationId": "patch_transfer_upload",
			"summary": "Send bytes from Upload-Offset; the last chunk commits the file",
			"tags": ["transfer"],
			"x-cloudy-access": "upload_token",
			"security": [{}],
			"parameters": [
				_TUS,
				_header("Upload-Offset", "Where these bytes start", schema={"type": "integer", "minimum": 0}),
			],
			"requestBody": {"required": True, "content": {"application/offset+octet-stream": {}}},
			"responses": {
				"204": {
					"description": "Accepted",
					"headers": {"Upload-Offset": {"schema": {"type": "integer"}}},
				},
				"201": {"description": "Committed (repeated idempotently)", "headers": _RESULT_HEADERS},
				"default": _PROBLEM,
			},
		},
		"delete": {
			"operationId": "delete_transfer_upload",
			"summary": "Cancel an upload that is not committed",
			"tags": ["transfer"],
			"x-cloudy-access": "upload_token",
			"security": [{}],
			"parameters": [_TUS],
			"responses": {"204": {"description": "Cancelled"}, "default": _PROBLEM},
		},
	},
	"/transfer/download/{token}": _signed_get("download", "Download a file (Range)"),
	"/transfer/derived/{token}": _signed_get("derived", "A thumbnail, preview or playable video"),
	"/transfer/archive/{token}": _signed_get("archive", "A ZIP of several items"),
}


def build_transfer() -> dict:
	"""The transfer service's client paths (uploads, downloads, derived files, archives)."""
	main = build()
	return {
		"openapi": "3.1.0",
		"info": {"title": "Cloudy transfer service", "version": main["info"]["version"]},
		"servers": [{"url": "/"}],
		"paths": TRANSFER_PATHS,
		"components": {"schemas": {"Problem": main["components"]["schemas"]["Problem"]}},
	}


def write(path: str) -> str:
	"""Write the description to `path` (used by `cloudy.sh openapi` to refresh docs/api/openapi.json), and
	the transfer service's beside it (transfer.openapi.json)."""
	import json
	import os

	for target, document in (
		(path, build()),
		(os.path.join(os.path.dirname(path), "transfer.openapi.json"), build_transfer()),
	):
		with open(target, "w") as f:
			json.dump(document, f, indent=1, sort_keys=True, default=str)
			f.write("\n")
	return path
