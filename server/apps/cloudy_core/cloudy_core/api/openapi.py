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
				else {"description": STATUS_TEXT.get(route.status, "OK"), "content": {"application/json": {}}}
			},
		}
		if route.app:
			operation["x-cloudy-app"] = route.app
		if route.access != "guest":
			operation["security"] = [{"session": [], "csrf": []}]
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


def write(path: str) -> str:
	"""Write the description to `path` (used by `cloudy.sh openapi` to refresh docs/api/openapi.json)."""
	import json

	with open(path, "w") as f:
		json.dump(build(), f, indent=1, sort_keys=True, default=str)
		f.write("\n")
	return path
