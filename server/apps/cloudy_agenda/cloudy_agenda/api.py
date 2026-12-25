"""Agenda API (D-190). Every route belongs to the app: refused while Agenda is off or without its role."""

from __future__ import annotations

import datetime as dt

from cloudy_core import collab
from cloudy_core.api.router import ApiError, ApiRequest, ApiResponse, Route
from cloudy_core.api.schema import BOOLEAN, nullable, obj, result, string
from cloudy_core.api.translation import translatable

from cloudy_agenda import agenda

APP = "agenda"
_STR = {"type": "string"}
_INT = {"type": "integer"}
UUID_FIELD = {"type": "string", "format": "uuid"}
LOCAL = {"type": "string", "pattern": r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(:\d{2})?"}
DATE = {"type": "string", "pattern": r"\d{4}-\d{2}-\d{2}"}
TIME = {"type": "string", "pattern": r"^\d{2}:\d{2}$"}
ZONE = string(1, 64)
OFFSETS = {
	"type": "array",
	"maxItems": agenda.MAX_OFFSETS,
	"items": {"type": "integer", "minimum": 0, "maximum": 43200},
}
PEOPLE = {
	"type": "array",
	"maxItems": 20,
	"items": obj({"id": UUID_FIELD, "role": {"type": "string", "enum": list(collab.ROLES)}}, ("id",)),
}
FIELDS = {
	"title": string(0, 140),
	"location": {**string(0, 255), "nullable": True},
	"notes": {**string(0, 2000), "nullable": True},
	"all_day": BOOLEAN,
	"start_local": LOCAL,
	"end_local": {**LOCAL, "nullable": True},
	"start_date": DATE,
	"end_date": {**DATE, "nullable": True},
	"time_zone": ZONE,
	"reminders": OFFSETS,
	"people": PEOPLE,
	"draft": BOOLEAN,
	"document": {**string(1, 140), "nullable": True},
}
PERSON = result({"id": _STR, "name": _STR, "initials": _STR})
EVENT = translatable(
	result(
		{
			"id": _STR,
			"title": _STR,
			"location": nullable(_STR),
			"notes": nullable(_STR),
			"all_day": BOOLEAN,
			"start_at": nullable(_STR),
			"end_at": nullable(_STR),
			"start_local": nullable(_STR),
			"end_local": nullable(_STR),
			"start_date": nullable(_STR),
			"end_date": nullable(_STR),
			"time_zone": _STR,
			"reminders": {"type": "array", "items": _INT},
			"role": {"type": "string", "enum": ["owner", *collab.ROLES]},
			"owner": nullable(PERSON),
			"people": {"type": "array", "items": PERSON},
			"updated_at": _STR,
			"seq": _INT,
			"draft": BOOLEAN,
			"document": nullable(
				result(
					{
						"id": _STR,
						"available": BOOLEAN,
						"name": _STR,
						"content_type": nullable(_STR),
						"size": _INT,
						"parent_id": nullable(_STR),
						"thumb": nullable(_STR),
						"preview": nullable(_STR),
					},
					("id", "available"),
				)
			),
			"admin_view": BOOLEAN,
		}
	)
)
CONFLICT = result({"id": _STR, "title": nullable(_STR), "start_at": _STR, "end_at": _STR})
SAVED = result({"event": EVENT, "conflicts": {"type": "array", "items": CONFLICT}})


def _instant(value: str, field: str) -> dt.datetime:
	try:
		parsed = dt.datetime.fromisoformat(value)
	except TypeError, ValueError:
		raise ApiError(
			400, "validation_error", "Expected a date and time with its offset", field=field
		) from None
	if parsed.tzinfo is None:
		raise ApiError(400, "validation_error", "The offset is required (e.g. Z or +01:00)", field=field)
	return parsed.astimezone(dt.UTC).replace(tzinfo=None)


def get_events(r: ApiRequest):
	return {
		"events": agenda.between(
			r.user, _instant(r.query.get("from"), "from"), _instant(r.query.get("to"), "to")
		)
	}


def get_upcoming(r: ApiRequest):
	return {"events": agenda.upcoming(r.user, r.query.get("limit") or 50)}


def get_drafts(r: ApiRequest):
	return {"events": agenda.drafts(r.user)}


def get_event(r: ApiRequest):
	return agenda.get(r.params["id"], r.user)


def post_event(r: ApiRequest):
	return ApiResponse(agenda.create(r.user, r.body), 201)


def patch_event(r: ApiRequest):
	return agenda.update(r.user, r.params["id"], r.body)


def delete_event(r: ApiRequest):
	agenda.delete(r.user, r.params["id"])
	return ApiResponse(None, 204)


def get_conflicts(r: ApiRequest):
	"""Before saving: who already has something at that time (the quick entry shows a gentle warning)."""
	zone = agenda._zone(r.query.get("time_zone"))
	span = agenda._span(
		{"start_local": r.query.get("start_local"), "end_local": r.query.get("end_local")}, zone
	)
	people = [collab.eligible_user(APP, p) for p in (r.query.get("people") or "").split(",") if p]
	return {
		"conflicts": agenda.conflicts(
			r.user, span["start_at"], span["end_at"], people, r.query.get("exclude")
		)
	}


def post_scan_appointments(r: ApiRequest):
	return ApiResponse(agenda.create_from_scan(r.user, r.body), 201)


def get_people(r: ApiRequest):
	return {"people": collab.people(APP, r.user)}


def get_admin_settings(r: ApiRequest):
	return agenda.admin_view_setting()


def put_admin_settings(r: ApiRequest):
	return agenda.set_admin_view(r.user, r.body.get("admin_view"))


ADMIN_SETTINGS = result({"admin_view": BOOLEAN, "changed_at": nullable(_STR), "changed_by": nullable(_STR)})


ROUTES = (
	Route(
		"GET",
		"agenda/events",
		get_events,
		app=APP,
		summary="Appointments overlapping a range (at most 62 days): `from` and `to` with their offsets",
		query=obj({"from": _STR, "to": _STR}, ("from", "to")),
		response=result({"events": {"type": "array", "items": EVENT}}),
	),
	Route(
		"GET",
		"agenda/upcoming",
		get_upcoming,
		app=APP,
		summary="Appointments that have not ended, soonest first",
		query=obj({"limit": {"type": "integer", "minimum": 1, "maximum": 200}}),
		response=result({"events": {"type": "array", "items": EVENT}}),
	),
	Route(
		"GET",
		"agenda/drafts",
		get_drafts,
		app=APP,
		summary="Your appointments saved from a scan before they were complete (complete one with `draft: false`)",
		response=result({"events": {"type": "array", "items": EVENT}}),
	),
	Route(
		"GET",
		"agenda/events/{id}",
		get_event,
		app=APP,
		summary="One appointment",
		errors=("not_found",),
		response=EVENT,
	),
	Route(
		"POST",
		"agenda/events",
		post_event,
		app=APP,
		status=201,
		summary="Create an appointment: wall-clock `start_local`/`end_local` (or `all_day` with dates) in `time_zone`; "
		"send your own `id` to make retries and Undo safe. Clashes come back in `conflicts`, the appointment is saved anyway. "
		"From Smart Scan: `scan` (the analysis id), `document` (a Drive file you can open) and `draft` (saved while "
		"the date or title is missing: no reminders, conflicts or people until completed)",
		body=obj({"id": UUID_FIELD, "scan": UUID_FIELD, **FIELDS}, ("time_zone",)),
		errors=("id_taken", "not_eligible", "validation_error", "document_unavailable"),
		response=SAVED,
	),
	Route(
		"PATCH",
		"agenda/events/{id}",
		patch_event,
		app=APP,
		summary="Change an appointment (only the fields sent; moving the start keeps the duration); reminders follow",
		body=obj(FIELDS),
		errors=(
			"not_found",
			"read_only",
			"owner_only",
			"not_eligible",
			"not_a_draft",
			"document_unavailable",
		),
		response=SAVED,
	),
	Route(
		"DELETE",
		"agenda/events/{id}",
		delete_event,
		app=APP,
		status=204,
		summary="Delete it for everyone (its creator) or remove it from your agenda (someone it concerns); creating the "
		"same id again restores it. Refused (`read_only`) for an appointment seen only through the administrators' view",
		errors=("not_found", "read_only"),
	),
	Route(
		"GET",
		"agenda/conflicts",
		get_conflicts,
		app=APP,
		summary="Appointments of you and the people given (account ids, comma-separated) at that time",
		query=obj(
			{"start_local": LOCAL, "end_local": LOCAL, "time_zone": ZONE, "people": _STR, "exclude": _STR},
			("start_local", "time_zone"),
		),
		errors=("not_eligible",),
		response=result({"conflicts": {"type": "array", "items": CONFLICT}}),
	),
	Route(
		"POST",
		"agenda/scan-appointments",
		post_scan_appointments,
		app=APP,
		status=201,
		summary="Smart Scan (D-195): create the appointments an analysis found clear (`auto.ready`, or the "
		"`items` given among them), or those ticked in the review (`reviewed`, as corrected), all or none, each "
		"linked to `document`. Ids are derived from the document, so "
		"a retry or a second scan of the same document returns them in `existing` instead of creating them again. "
		"The person the document names is added when their account can still use Agenda",
		body=obj(
			{
				"scan": UUID_FIELD,
				"time_zone": ZONE,
				"items": {"type": "array", "maxItems": 20, "items": {"type": "integer", "minimum": 0}},
				# The items ticked in Smart Scan's review, as corrected (D-195): created even when past.
				"reviewed": {
					"type": "array",
					"minItems": 1,
					"maxItems": 20,
					"items": obj(
						{
							"item": {"type": "integer", "minimum": 0},
							"date": DATE,
							"start": TIME,
							"end": {**TIME, "nullable": True},
							"title": string(1, 140),
							"location": {**string(0, 255), "nullable": True},
							"notes": {**string(0, 2000), "nullable": True},
							"people": {"type": "array", "maxItems": 20, "items": UUID_FIELD},
						},
						("item",),
					),
				},
				"reminders": OFFSETS,
				"document": {**string(1, 140), "nullable": True},
			},
			("scan", "time_zone"),
		),
		errors=("not_found", "not_ready", "validation_error", "document_unavailable"),
		response=result(
			{
				"created": {"type": "array", "items": EVENT},
				"existing": {"type": "array", "items": EVENT},
				"concerns": nullable(_STR),
			}
		),
	),
	Route(
		"GET",
		"agenda/people",
		get_people,
		app=APP,
		summary="Accounts of this server that can use Agenda",
		response=result({"people": {"type": "array", "items": PERSON}}),
	),
	Route(
		"GET",
		"admin/agenda",
		get_admin_settings,
		access="admin",
		summary="Agenda administration (D-201): whether administrators see every appointment (read-only)",
		response=ADMIN_SETTINGS,
	),
	Route(
		"PUT",
		"admin/agenda",
		put_admin_settings,
		access="admin",
		summary="Turn the administrators' view of every appointment on or off (read-only; audited)",
		body=obj({"admin_view": BOOLEAN}, ("admin_view",)),
		errors=("validation_error",),
		response=ADMIN_SETTINGS,
	),
)
