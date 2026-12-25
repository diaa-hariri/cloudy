"""Translation of what people write (D-216): corrections, administration and the worker's routes.

The translations themselves travel with the records of each app, as `i18n`."""

from __future__ import annotations

from cloudy_core import audit, translation
from cloudy_core.api.router import ApiError, ApiRequest, Route
from cloudy_core.api.schema import BOOLEAN, nullable, obj, result, string
from cloudy_core.translation import ALLOWED, DEFAULTS, LANGS, LIMITS, MAX_CHARS, jobs

_STR = {"type": "string"}
_INT = {"type": "integer"}
LANG = {"type": "string", "enum": list(LANGS)}

TEXT_VIEW = result(
	{
		"lang": nullable({"type": "string", "description": "Language of the original: en, fr, ar or other"}),
		"state": {"type": "string", "enum": ["pending", "done", "failed"]},
		"text": {
			"type": "object",
			"additionalProperties": _STR,
			"description": "Translations by language; one that is missing was not reliable: show the original",
		},
		"manual": {"type": "array", "items": LANG, "description": "Languages worded by a person"},
	},
	("lang", "state", "text"),
)


def translatable(schema: dict) -> dict:
	"""A record that may carry `i18n`: {field: translations}. Absent for older servers or without translation."""
	return {
		**schema,
		"properties": {**schema["properties"], "i18n": {"type": "object", "additionalProperties": TEXT_VIEW}},
	}


def _target(r: ApiRequest) -> tuple[str, str, str, str]:
	from cloudy_core.apps import access_for

	app, kind = r.params["app"], r.params["kind"]
	if not access_for(r.user).get(app):
		raise ApiError(404, "not_found", "Nothing to translate here")
	return app, kind, r.params["id"], r.body["field"]


def correct(r: ApiRequest):
	return translation.correct(r.user, *_target(r), r.body["lang"], r.body["text"])


def again(r: ApiRequest):
	return translation.again(r.user, *_target(r))


def admin_status(_r: ApiRequest):
	return translation.status()


def admin_update(r: ApiRequest):
	translation.save_settings(r.body)
	audit.record("translation.settings", subject=r.user, fields=sorted(r.body))
	return translation.status()


def admin_retry(_r: ApiRequest):
	return {"queued": translation.requeue_failed()}


def i_claim(r: ApiRequest):
	return jobs.claim(r.body or {})


def i_report(r: ApiRequest):
	return jobs.report(r.body)


PLACE = "{app}/{kind}/{id}"
FIELD = {
	"type": "string",
	"enum": sorted({f for kinds in ALLOWED.values() for fs in kinds.values() for f in fs}),
}
SETTINGS = {
	k: BOOLEAN
	if isinstance(v, bool)
	else {"type": "integer", "minimum": LIMITS[k][0], "maximum": LIMITS[k][1]}
	for k, v in DEFAULTS.items()
}
_TEXT = {**string(0, 4 * MAX_CHARS), "nullable": True}

ROUTES = (
	Route(
		"PUT",
		f"translation/{PLACE}",
		correct,
		summary="Word a translation yourself (who can change the record). The original is not touched; a new original "
		"replaces it",
		body=obj({"field": FIELD, "lang": LANG, "text": string(1, MAX_CHARS)}, ("field", "lang", "text")),
		errors=("not_found", "read_only", "not_translated"),
		response=TEXT_VIEW,
	),
	Route(
		"POST",
		f"translation/{PLACE}/again",
		again,
		summary="Translate a text once more (who can change the record)",
		body=obj({"field": FIELD}, ("field",)),
		errors=("not_found", "read_only"),
		response=TEXT_VIEW,
	),
	Route(
		"GET",
		"admin/translation",
		admin_status,
		access="admin",
		summary="Translation: settings, queue, engine",
	),
	Route(
		"PATCH",
		"admin/translation",
		admin_update,
		access="admin",
		body=obj(SETTINGS),
		summary="Turn translation on or off, pause it, or change its limits",
	),
	Route(
		"POST",
		"admin/translation/retry",
		admin_retry,
		access="admin",
		summary="Try the failed texts again",
		response=result({"queued": _INT}),
	),
	Route(
		"POST",
		"internal/translation/claim",
		i_claim,
		access="service",
		body=obj(
			{
				"worker": string(0, 64),
				"contract": _INT,
				"tasks": {"type": "array", "items": string(1, 16), "maxItems": 4},
				"ready": BOOLEAN,
				"fresh": BOOLEAN,
				"stats": {"type": "object", "additionalProperties": True},
			}
		),
		summary="Lease one text to translate",
	),
	Route(
		"POST",
		"internal/translation/report",
		i_report,
		access="service",
		body=obj(
			{
				"id": _INT,
				"lease": string(36, 36),
				"lang": string(0, 8),
				"texts": obj(dict.fromkeys(LANGS, _TEXT)),
				"unsure": {"type": "array", "items": LANG, "maxItems": 3},
				"model": string(0, 80),
				"ms": _INT,
				"error": string(0, 80),
				"permanent": BOOLEAN,
			},
			("id", "lease"),
		),
		summary="The translation of a leased text, or why there is none",
	),
)
