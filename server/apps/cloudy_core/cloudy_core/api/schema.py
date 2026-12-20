"""A small JSON Schema subset used to validate request bodies and query strings.

The same schema objects are published in the OpenAPI document, so the documented contract and the
enforced contract cannot drift apart. Supported keywords: type (object, string, integer, number, boolean,
array), properties, required, additionalProperties (default false), minLength, maxLength, pattern,
enum, format (email, uuid), minimum, maximum, items, maxItems, nullable, description.
"""

from __future__ import annotations

import math
import re
from typing import Any

EMAIL = re.compile(r"^[^@\s]{1,64}@[^@\s.][^@\s]{0,253}\.[^@\s]{2,}$")
UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
FORMATS = {"email": EMAIL, "uuid": UUID}


class SchemaError(Exception):
	def __init__(self, errors: list[dict[str, str]]):
		super().__init__("invalid request")
		self.errors = errors


def validate(schema: dict, value: Any) -> None:
	errors: list[dict[str, str]] = []
	_check(schema, value, "", errors)
	if errors:
		raise SchemaError(errors[:20])


def coerce_query(schema: dict, query: dict[str, str]) -> dict[str, Any]:
	"""Convert query-string values to the types the schema declares, then validate."""
	properties = schema.get("properties", {})
	result: dict[str, Any] = {}
	errors: list[dict[str, str]] = []
	for key, raw in query.items():
		spec = properties.get(key)
		if spec is None:
			errors.append({"field": key, "message": "is not allowed"})
		elif spec.get("type") == "integer":
			try:
				result[key] = int(raw)
			except TypeError, ValueError:
				errors.append({"field": key, "message": "must be an integer"})
		elif spec.get("type") == "boolean":
			if raw not in ("true", "false"):
				errors.append({"field": key, "message": "must be true or false"})
			else:
				result[key] = raw == "true"
		else:
			result[key] = raw
	if errors:
		raise SchemaError(errors)
	validate(schema, result)
	return result


def _error(errors: list, path: str, message: str) -> None:
	errors.append({"field": path or "(body)", "message": message})


def _check(schema: dict, value: Any, path: str, errors: list) -> None:
	if value is None and schema.get("nullable"):
		return
	kind = schema.get("type")
	if kind == "object":
		if not isinstance(value, dict):
			return _error(errors, path, "must be an object")
		properties = schema.get("properties", {})
		for name in schema.get("required", ()):
			if name not in value:
				_error(errors, _join(path, name), "is required")
		for key, item in value.items():
			if key in properties:
				_check(properties[key], item, _join(path, key), errors)
			elif not schema.get("additionalProperties", False):
				_error(errors, _join(path, str(key)[:64]), "is not allowed")
	elif kind == "string":
		if not isinstance(value, str):
			return _error(errors, path, "must be a string")
		if len(value) < schema.get("minLength", 0):
			_error(errors, path, f"must be at least {schema['minLength']} characters")
		if "maxLength" in schema and len(value) > schema["maxLength"]:
			_error(errors, path, f"must be at most {schema['maxLength']} characters")
		if "enum" in schema and value not in schema["enum"]:
			_error(errors, path, "must be one of: " + ", ".join(schema["enum"]))
		if "pattern" in schema and not re.fullmatch(schema["pattern"], value):
			_error(errors, path, "has an invalid format")
		if "format" in schema and not FORMATS[schema["format"]].match(value):
			_error(errors, path, f"must be a valid {schema['format']}")
	elif kind == "integer":
		if not isinstance(value, int) or isinstance(value, bool):
			return _error(errors, path, "must be an integer")
		if "minimum" in schema and value < schema["minimum"]:
			_error(errors, path, f"must be at least {schema['minimum']}")
		if "maximum" in schema and value > schema["maximum"]:
			_error(errors, path, f"must be at most {schema['maximum']}")
	elif kind == "number":
		if not isinstance(value, int | float) or isinstance(value, bool) or not math.isfinite(value):
			return _error(errors, path, "must be a number")
		if "minimum" in schema and value < schema["minimum"]:
			_error(errors, path, f"must be at least {schema['minimum']}")
		if "maximum" in schema and value > schema["maximum"]:
			_error(errors, path, f"must be at most {schema['maximum']}")
	elif kind == "boolean":
		if not isinstance(value, bool):
			_error(errors, path, "must be true or false")
	elif kind == "array":
		if not isinstance(value, list):
			return _error(errors, path, "must be an array")
		if "maxItems" in schema and len(value) > schema["maxItems"]:
			_error(errors, path, f"must have at most {schema['maxItems']} items")
		for index, item in enumerate(value):
			_check(schema.get("items", {}), item, f"{path}[{index}]", errors)
	else:
		raise ValueError(f"unsupported schema type {kind!r}")


def _join(path: str, key: str) -> str:
	return f"{path}.{key}" if path else key


# Reusable building blocks.
def obj(properties: dict, required: tuple[str, ...] = (), description: str | None = None) -> dict:
	schema: dict = {"type": "object", "properties": properties, "additionalProperties": False}
	if required:
		schema["required"] = list(required)
	if description:
		schema["description"] = description
	return schema


def result(properties: dict, required: tuple[str, ...] | None = None) -> dict:
	"""A response object for the OpenAPI document: every listed property is present (unless `required`
	says otherwise); further properties may be added by later versions, so clients ignore unknown ones."""
	return {
		"type": "object",
		"properties": properties,
		"required": list(properties if required is None else required),
	}


def nullable(schema: dict) -> dict:
	return {"anyOf": [schema, {"type": "null"}]}


def string(min_length: int = 0, max_length: int = 255, **extra) -> dict:
	return {"type": "string", "minLength": min_length, "maxLength": max_length, **extra}


EMAIL_FIELD = {"type": "string", "format": "email", "maxLength": 140}
PASSWORD_FIELD = {"type": "string", "minLength": 1, "maxLength": 256}
# Single-use link tokens: 32 random bytes, URL-safe base64 without padding.
TOKEN_FIELD = {"type": "string", "pattern": r"[A-Za-z0-9_-]{43}", "minLength": 43, "maxLength": 43}
NAME_FIELD = string(1, 140)
BOOLEAN = {"type": "boolean"}


# What produced an uploaded file (D-174, shared with Lens `origin` of D-175): optional and additive; clients
# send it only when discovery lists the feature. Version 1.
UPLOAD_SOURCE = obj(
	{
		"v": {"type": "integer", "minimum": 1, "maximum": 1},
		"kind": {"type": "string", "enum": ["scan", "printer-escl", "upload", "sync", "share", "import"]},
		"client": string(1, 32, pattern=r"^[a-z0-9][a-z0-9._-]*$"),
		"pages": {"type": "integer", "minimum": 1, "maximum": 1000},
		"ocr": {"type": "string", "enum": ["on-device", "none"]},
		# Feature drive.upload_naming_v1: already named by Smart Scan in Automatic mode, Drive does not rename it.
		"naming": {"type": "string", "enum": ["off"]},
	},
	("v", "kind"),
)
