"""Smart Scan API (D-192): analyses of scanned documents for Agenda, Tempo, Drive and Cloudy Home.

Open to accounts that can use at least one of Agenda, Tempo or Drive; a scan started from one of them needs that
app. Nothing is created from an analysis here: the person reviews the proposal and saves it with the app's own
routes (which accept the analysis id to recognise the same document saved twice).
"""

from __future__ import annotations

from cloudy_core.api.auth import limit
from cloudy_core.api.router import ApiError, ApiRequest, ApiResponse, Route
from cloudy_core.api.schema import BOOLEAN, nullable, obj, result, string
from cloudy_core.docintel import service

_STR = {"type": "string"}
_INT = {"type": "integer"}
UUID_FIELD = {"type": "string", "format": "uuid"}
DATE = {"type": "string", "pattern": r"\d{4}-\d{2}-\d{2}"}
NUM = {"type": "number"}
FOLDER_ID = {**string(1, 140), "nullable": True}
LINE = obj(
	{
		"t": string(0, 2000),
		"x": NUM,
		"y": NUM,
		"w": NUM,
		"s": NUM,
		"c": {"type": "number", "minimum": 0, "maximum": 1},
	},
	("t",),
)
PAGE = obj(
	{"w": NUM, "h": NUM, "lines": {"type": "array", "maxItems": 600, "items": LINE}},
	("lines",),
)
LAYOUT = obj({"pages": {"type": "array", "minItems": 1, "maxItems": 8, "items": PAGE}}, ("pages",))
FILE = obj(
	{
		"size": {"type": "integer", "minimum": 1},
		"content_type": string(1, 100),
		"sha256": {"type": "string", "pattern": "^[0-9a-f]{64}$"},
	},
	("size", "content_type"),
)
FOLDER = nullable(result({"id": _STR, "name": nullable(_STR), "available": BOOLEAN}))
PREFS = result({"drive": BOOLEAN, "save_original": BOOLEAN, "agenda_folder": FOLDER, "tempo_folder": FOLDER})
ANALYSIS = result(
	{
		"id": _STR,
		"source": _STR,
		"state": {"type": "string", "enum": ["uploading", "reading", "ready", "expired"]},
		"pages": _INT,
		"pages_read": _INT,
		"expires_at": _STR,
		"destinations": {"type": "array", "items": _STR},
		"drive_file": nullable(_STR),
		"result": nullable({"type": "object"}),
		"duplicates": {"type": "array", "items": {"type": "object"}},
		"text": {"type": "array", "items": nullable({"type": "object"})},
	},
	(
		"id",
		"source",
		"state",
		"pages",
		"pages_read",
		"expires_at",
		"destinations",
		"drive_file",
		"result",
		"duplicates",
	),
)


def post_analysis(r: ApiRequest):
	b = r.body
	limit("scan-analyze", r.user, 60, 3600)
	given = [k for k in ("text", "files", "drive_file") if b.get(k)]
	if len(given) != 1:
		raise ApiError(400, "validation_error", "Send exactly one of text, files or drive_file")
	service.set_language(r.user, b["id"], b.get("lang"))
	if given[0] == "text":
		return ApiResponse(
			{
				"analysis": service.create_from_text(r.user, b["id"], b["source"], b["text"], b.get("today")),
				"uploads": [],
			},
			201,
		)
	if given[0] == "files":
		return ApiResponse(
			service.create_from_files(r.user, b["id"], b["source"], b["files"], b.get("today")), 201
		)
	return ApiResponse(
		{
			"analysis": service.create_from_drive(
				r.user, b["id"], b["source"], b["drive_file"], b.get("today")
			),
			"uploads": [],
		},
		201,
	)


def get_analysis(r: ApiRequest):
	return service.get(r.user, r.params["id"], r.query.get("text") in ("1", "true"))


def delete_analysis(r: ApiRequest):
	service.discard(r.user, r.params["id"])
	return ApiResponse(None, 204)


def get_prefs(r: ApiRequest):
	service.require_source(r.user, "home")
	return service.prefs(r.user)


def put_prefs(r: ApiRequest):
	service.require_source(r.user, "home")
	return service.save_prefs(r.user, r.body or {})


ROUTES = (
	Route(
		"POST",
		"scan/analyses",
		post_analysis,
		status=201,
		summary="Start a Smart Scan analysis with your own `id`: `text` (lines read on the device), `files` (up to 8 "
		"pictures or one PDF: transfer tickets come back in `uploads`) or `drive_file` (a Drive file you can open). "
		"`source` is where the scan was started; `today` your local date. Nothing is created from it",
		body=obj(
			{
				"id": UUID_FIELD,
				"source": {"type": "string", "enum": list(service.SOURCES)},
				"today": DATE,
				"text": LAYOUT,
				"files": {"type": "array", "minItems": 1, "maxItems": service.MAX_FILES, "items": FILE},
				"drive_file": string(1, 140),
				# The language the person uses Cloudy in: generated titles and names follow it (D-195).
				"lang": {"type": "string", "enum": ["en", "fr", "ar"]},
			},
			("id", "source"),
		),
		errors=(
			"app_unavailable",
			"id_taken",
			"validation_error",
			"unsupported_type",
			"file_too_large",
			"quota_exceeded",
			"not_found",
			"rate_limited",
		),
		response=result({"analysis": ANALYSIS, "uploads": {"type": "array", "items": {"type": "object"}}}),
	),
	Route(
		"GET",
		"scan/analyses/{id}",
		get_analysis,
		summary="An analysis: its state while files are read, then the proposal (kind, destination, fields with "
		"their confidence) and records already made from the same document. `text=1`: also the lines read on each "
		"picture with their place, to make the searchable PDF saved in Drive",
		query=obj({"text": {"type": "string", "enum": ["0", "1", "true", "false"]}}),
		errors=("not_found",),
		response=ANALYSIS,
	),
	Route(
		"DELETE",
		"scan/analyses/{id}",
		delete_analysis,
		status=204,
		summary="End an analysis now: its temporary files are deleted (a copy saved in Drive stays)",
	),
	Route(
		"GET",
		"scan/settings",
		get_prefs,
		summary="Your Smart Scan settings: keep the original in Drive, default folders for Agenda and Tempo",
		errors=("app_unavailable",),
		response=PREFS,
	),
	Route(
		"PUT",
		"scan/settings",
		put_prefs,
		summary="Change your Smart Scan settings (only the fields sent; a folder must be one you can add files to)",
		body=obj({"save_original": BOOLEAN, "agenda_folder": FOLDER_ID, "tempo_folder": FOLDER_ID}),
		errors=("app_unavailable", "not_found"),
		response=PREFS,
	),
)
