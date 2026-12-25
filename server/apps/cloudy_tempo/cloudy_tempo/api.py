"""Tempo API (D-190). Every route belongs to the app: refused while Tempo is off or without its role.
Payment status is a record only: Tempo never connects to a bank or a payment service."""

from __future__ import annotations

from cloudy_core import collab
from cloudy_core.api.router import ApiRequest, ApiResponse, Route
from cloudy_core.api.schema import BOOLEAN, nullable, obj, result, string
from cloudy_core.api.translation import translatable

from cloudy_tempo import tempo

APP = "tempo"
_STR = {"type": "string"}
_INT = {"type": "integer"}
UUID_FIELD = {"type": "string", "format": "uuid"}
DATE = {"type": "string", "pattern": r"\d{4}-\d{2}-\d{2}"}
REPEAT = {
	**obj(
		{
			"freq": {"type": "string", "enum": list(tempo.FREQS)},
			"interval": {"type": "integer", "minimum": 1, "maximum": 99},
			"until": {**DATE, "nullable": True},
		},
		("freq",),
	),
	"nullable": True,
}
FIELDS = {
	"title": string(0, 140),
	"notes": {**string(0, 2000), "nullable": True},
	"due": {**DATE, "nullable": True},
	"repeat": REPEAT,
	"amount": {"type": "number", "minimum": 0, "maximum": 999999999, "nullable": True},
	"currency": {"type": "string", "pattern": "[A-Za-z]{3}", "nullable": True},
	"remind_days": {
		"type": "array",
		"maxItems": 6,
		"items": {"type": "integer", "minimum": 0, "maximum": 30},
	},
	"remind_time": {"type": "string", "pattern": r"([01]\d|2[0-3]):[0-5]\d"},
	"time_zone": string(1, 64),
	"draft": BOOLEAN,
	"document": {**string(1, 140), "nullable": True},
}
PERSON = result({"id": _STR, "name": _STR, "initials": _STR})
DONE = result(
	{
		"occurrence": _STR,
		"status": {"type": "string", "enum": list(tempo.STATUSES)},
		"at": _STR,
		"by": nullable(PERSON),
	}
)
ITEM = translatable(
	result(
		{
			"id": _STR,
			"title": _STR,
			"notes": nullable(_STR),
			"amount": nullable({"type": "number"}),
			"currency": nullable(_STR),
			"anchor": nullable(_STR),
			"repeat": nullable(result({"freq": _STR, "interval": _INT, "until": nullable(_STR)})),
			"occurrence": nullable(_STR),
			"due": nullable(_STR),
			"snoozed": BOOLEAN,
			"days_left": nullable(_INT),
			"finished": BOOLEAN,
			"last": nullable(DONE),
			"remind_days": {"type": "array", "items": _INT},
			"remind_time": _STR,
			"time_zone": _STR,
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
		}
	)
)
DETAIL = {**ITEM, "properties": {**ITEM["properties"], "history": {"type": "array", "items": DONE}}}


def get_items(r: ApiRequest):
	return tempo.items_for(r.user, drafts=r.query.get("drafts") in ("1", "true"))


def post_item(r: ApiRequest):
	return ApiResponse(tempo.create(r.user, r.body), 201)


def get_item(r: ApiRequest):
	return tempo.get(r.params["id"], r.user)


def patch_item(r: ApiRequest):
	return tempo.update(r.user, r.params["id"], r.body)


def delete_item(r: ApiRequest):
	tempo.delete(r.user, r.params["id"])
	return ApiResponse(None, 204)


def post_complete(r: ApiRequest):
	return tempo.complete(r.user, r.params["id"], r.body["occurrence"], r.body["status"])


def post_reopen(r: ApiRequest):
	return tempo.reopen(r.user, r.params["id"], r.body["occurrence"])


def post_snooze(r: ApiRequest):
	return tempo.snooze(r.user, r.params["id"], r.body["occurrence"], r.body["until"])


def put_member(r: ApiRequest):
	return tempo.share(r.user, r.params["id"], r.params["account_id"], r.body["role"])


def delete_member(r: ApiRequest):
	tempo.unshare(r.user, r.params["id"], r.params["account_id"])
	return ApiResponse(None, 204)


def get_people(r: ApiRequest):
	return {"people": collab.people(APP, r.user)}


OCC = obj({"occurrence": DATE}, ("occurrence",))
ROUTES = (
	Route(
		"GET",
		"tempo/items",
		get_items,
		app=APP,
		summary="Your reminders and due dates, soonest first. `drafts=1`: also your drafts saved from Smart Scan "
		"(their `anchor` and `due` may be null; left out otherwise, for clients that predate drafts)",
		query=obj({"drafts": {"type": "string", "enum": ["0", "1", "true", "false"]}}),
		response=result({"items": {"type": "array", "items": ITEM}, "seq": _INT}),
	),
	Route(
		"POST",
		"tempo/items",
		post_item,
		app=APP,
		status=201,
		summary="Create a reminder: first `due` date, optional `repeat`, amount and reminder days; send your own `id` to "
		"make retries and Undo safe. From Smart Scan: `scan` (the analysis id), `document` (a Drive file you can open) "
		"and `draft` (saved while the due date or title is missing: no reminders or sharing until completed)",
		body=obj({"id": UUID_FIELD, "scan": UUID_FIELD, **FIELDS}, ("time_zone",)),
		errors=("id_taken", "validation_error", "document_unavailable"),
		response=DETAIL,
	),
	Route(
		"GET",
		"tempo/items/{id}",
		get_item,
		app=APP,
		summary="One reminder with its history",
		errors=("not_found",),
		response=DETAIL,
	),
	Route(
		"PATCH",
		"tempo/items/{id}",
		patch_item,
		app=APP,
		summary="Change a reminder (only the fields sent); a new date or repetition moves the open occurrence; "
		"`draft: false` completes a draft (a title and a due date are then required)",
		body=obj(FIELDS),
		errors=("not_found", "read_only", "not_a_draft", "document_unavailable", "validation_error"),
		response=DETAIL,
	),
	Route(
		"DELETE",
		"tempo/items/{id}",
		delete_item,
		app=APP,
		status=204,
		summary="Delete it (its creator) or stop seeing it (someone it was shared with)",
		errors=("not_found",),
	),
	Route(
		"POST",
		"tempo/items/{id}/complete",
		post_complete,
		app=APP,
		summary="Record the current occurrence as done or paid (a record only); the next date follows",
		body=obj(
			{"occurrence": DATE, "status": {"type": "string", "enum": list(tempo.STATUSES)}},
			("occurrence", "status"),
		),
		errors=("not_found", "read_only", "not_current"),
		response=DETAIL,
	),
	Route(
		"POST",
		"tempo/items/{id}/reopen",
		post_reopen,
		app=APP,
		summary="Undo the latest completion",
		body=OCC,
		errors=("not_found", "read_only", "not_latest"),
		response=DETAIL,
	),
	Route(
		"POST",
		"tempo/items/{id}/snooze",
		post_snooze,
		app=APP,
		summary="Move the current occurrence to another date (the series keeps its dates)",
		body=obj({"occurrence": DATE, "until": DATE}, ("occurrence", "until")),
		errors=("not_found", "read_only", "not_current"),
		response=DETAIL,
	),
	Route(
		"PUT",
		"tempo/items/{id}/members/{account_id}",
		put_member,
		app=APP,
		summary="Share with an account of this server that can use Tempo, or change its role (creator only)",
		body=obj({"role": {"type": "string", "enum": list(collab.ROLES)}}, ("role",)),
		errors=("not_found", "owner_only", "not_eligible", "already_owner", "draft"),
		response=DETAIL,
	),
	Route(
		"DELETE",
		"tempo/items/{id}/members/{account_id}",
		delete_member,
		app=APP,
		status=204,
		summary="Stop sharing with someone (creator), or leave (your own account id)",
		errors=("not_found", "owner_only"),
	),
	Route(
		"GET",
		"tempo/people",
		get_people,
		app=APP,
		summary="Accounts of this server that can use Tempo",
		response=result({"people": {"type": "array", "items": PERSON}}),
	),
)
