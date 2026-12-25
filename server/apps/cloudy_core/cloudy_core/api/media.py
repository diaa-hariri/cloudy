"""Internal routes for the cloudy-media worker (service only). Derived images are authorised by
`internal/storage/access`, like downloads."""

from __future__ import annotations

from cloudy_core.api.router import ApiRequest, Route
from cloudy_core.api.schema import BOOLEAN, obj, string
from cloudy_core.storage import media

UUID = {"type": "string", "format": "uuid"}
INT = {"type": "integer", "minimum": 0}
NUM = {"type": "number", "nullable": True}
TEXT = {"type": "string", "maxLength": 200, "nullable": True}


def _b(r: ApiRequest) -> dict:
	return r.body or {}


def i_claim(r: ApiRequest):
	b = _b(r)
	jobs = media.claim(
		b.get("limit", 1),
		b.get("worker", ""),
		b.get("lane", ""),
		b.get("contract", 0),
		b.get("tasks"),
		b.get("version", ""),
	)
	return {"jobs": jobs}


def i_release(r: ApiRequest):
	b = _b(r)
	media.release(b["job"], b["task"], b.get("worker", ""), b.get("lane", ""))
	return {}


def i_done(r: ApiRequest):
	b = _b(r)
	if b["task"] == "play":
		media.play_done(b["job"])
	elif b["task"] == "doc":
		media.doc_done(b["job"])
	elif b["task"] == "motion":
		media.motion_done(b["job"])
	elif b["task"] == "tile":
		media.tile_done(b["job"], b.get("placeholder"))
	elif b["task"] == "recolour":
		media.recolour_done(b["job"], b.get("placeholder"))
	elif b["task"] == "doctext":
		from cloudy_core.storage import doctext

		doctext.done(b["job"], b.get("layout"))
	elif b["task"] == "docpages":
		from cloudy_core.storage import doctext

		doctext.done(b["job"], {"rendered": b.get("rendered")})
	elif b["task"] == "looks":
		from cloudy_core.storage import doctext

		doctext.done(b["job"], {"rendered": b.get("rendered"), "look": b.get("look")})
	elif b["task"] == "meta":
		media.meta_done(b["job"], b.get("meta") or {})
	elif b.get("result"):
		media.done(b["job"], b["result"])
	return {}


def i_extend(r: ApiRequest):
	b = _b(r)
	return {"extended": media.extend(b["job"], b["task"])}


def i_failed(r: ApiRequest):
	b = _b(r)
	media.failed(b["job"], b.get("error", ""), bool(b.get("permanent")), b.get("task") or "derive")
	return {}


TASK = {
	"type": "string",
	"enum": ["derive", "play", "doc", "motion", "meta", "tile", "recolour", "doctext", "docpages", "looks"],
}
# Full metadata of an original: short strings and numbers under known keys (media.META_KEYS).
META = {
	"type": "object",
	"additionalProperties": True,
	"description": "Known keys only are kept (storage/media.py META_KEYS); values are short strings or numbers",
}


# A PDF's text layer (task "doctext"): pages of lines with position and size; bounded again by doctext.clean.
_N = {"type": "number"}
_LINE = {"type": "object", "properties": {"t": string(0, 2000), "x": _N, "y": _N, "w": _N, "s": _N}}
_PAGE = {
	"type": "object",
	"properties": {"w": _N, "h": _N, "lines": {"type": "array", "maxItems": 2000, "items": _LINE}},
}
LAYOUT = {"type": "object", "properties": {"pages": {"type": "array", "maxItems": 8, "items": _PAGE}}}


# A gallery tile's ThumbHash (at most 25 bytes) in standard base64.
PLACEHOLDER = {"type": "string", "pattern": "^[A-Za-z0-9+/]{8,46}={0,2}$", "maxLength": 48}


RESULT = obj(
	{
		"width": INT,
		"height": INT,
		"duration": {"type": "number", "minimum": 0},
		"taken_at": {"type": "string", "maxLength": 40, "nullable": True},
		"taken_offset": {"type": "string", "maxLength": 8, "nullable": True},
		"camera_make": TEXT,
		"camera_model": TEXT,
		"lens_model": TEXT,
		"latitude": NUM,
		"longitude": NUM,
		"phash": {"type": "string", "maxLength": 16, "nullable": True},
		"variants": {"type": "array", "items": string(1, 16), "maxItems": 4},
		"playable": BOOLEAN,
	},
	("width", "height", "variants"),
)


def _internal(path, handler, body, summary):
	return Route("POST", "internal/" + path, handler, access="service", body=body, summary=summary)


ROUTES = (
	_internal(
		"media/claim",
		i_claim,
		obj(
			{
				"limit": INT,
				"worker": string(0, 64),
				"lane": {"type": "string", "enum": ["derive", "play", "doc"]},
				"contract": INT,
				"version": string(0, 32),
				"tasks": {"type": "array", "items": string(1, 16), "maxItems": 16},
			}
		),
		"Lease media jobs (only tasks the worker declares under a compatible contract)",
	),
	_internal(
		"media/done",
		i_done,
		obj(
			{
				"job": UUID,
				"task": TASK,
				"result": RESULT,
				"meta": META,
				"placeholder": PLACEHOLDER,
				"layout": LAYOUT,
				"rendered": {"type": "integer", "minimum": 0, "maximum": 8},
				"look": {
					"type": "object",
					"additionalProperties": True,
					"description": "How a video file was written (known keys only are kept, cloudy_lens.sources.clean_look)",
				},
			},
			("job", "task"),
		),
		"Media job result",
	),
	_internal(
		"media/release",
		i_release,
		obj(
			{"job": UUID, "task": string(1, 16), "worker": string(0, 64), "lane": string(0, 16)},
			("job", "task"),
		),
		"Give a job back unprocessed (task or contract not supported by the worker)",
	),
	_internal(
		"media/extend",
		i_extend,
		obj({"job": UUID, "task": {"type": "string", "enum": ["play", "motion"]}}, ("job", "task")),
		"Keep the lease of a conversion that is progressing (contract 8)",
	),
	_internal(
		"media/failed",
		i_failed,
		obj({"job": UUID, "task": TASK, "error": string(0, 500), "permanent": BOOLEAN}, ("job",)),
		"Media job failed",
	),
)
