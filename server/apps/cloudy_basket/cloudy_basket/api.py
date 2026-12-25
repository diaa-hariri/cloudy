"""Basket API (D-190). Every route belongs to the app: refused while Basket is off or without its role."""

from __future__ import annotations

from cloudy_core import collab, translation
from cloudy_core.api.router import ApiRequest, ApiResponse, Route
from cloudy_core.api.schema import BOOLEAN, nullable, obj, result, string
from cloudy_core.api.translation import TEXT_VIEW, translatable

from cloudy_basket import basket

APP = "basket"
UUID_FIELD = {"type": "string", "format": "uuid"}
NAME = string(1, 140)
QUANTITY = {"type": "number", "minimum": 0.001, "maximum": 99999, "nullable": True}
UNIT = {"type": "string", "enum": list(basket.UNITS), "nullable": True}
NOTE = {**string(0, 500), "nullable": True}
ROLE = {"type": "string", "enum": list(collab.ROLES)}

_STR = {"type": "string"}
_INT = {"type": "integer"}
PERSON = result({"id": _STR, "name": _STR, "initials": _STR})
ITEM = translatable(
	result(
		{
			"id": _STR,
			"name": _STR,
			"quantity": nullable({"type": "number"}),
			"unit": nullable(_STR),
			"note": nullable(_STR),
			"purchased": BOOLEAN,
			"purchased_by": nullable(PERSON),
			"purchased_at": nullable(_STR),
			"added_by": nullable(PERSON),
			"created_at": _STR,
			"updated_at": _STR,
			"seq": _INT,
			"deleted": BOOLEAN,
		},
		("id", "seq", "deleted"),
	)
)
LIST = translatable(
	result(
		{
			"id": _STR,
			"name": _STR,
			"role": {"type": "string", "enum": ["owner", *collab.ROLES]},
			"owner": nullable(PERSON),
			"members": {"type": "array", "items": PERSON},
			"remaining": _INT,
			"purchased": _INT,
			"shopping": nullable(result({"person": nullable(PERSON), "since": _STR})),
			"updated_at": _STR,
			"seq": _INT,
		}
	)
)
DETAIL = result({"list": LIST, "items": {"type": "array", "items": ITEM}, "full": BOOLEAN, "seq": _INT})


def get_lists(r: ApiRequest):
	return basket.lists_for(r.user)


def create_list(r: ApiRequest):
	return ApiResponse(basket.create_list(r.user, r.body["name"], r.body.get("id")), 201)


def get_list(r: ApiRequest):
	return basket.list_detail(r.params["id"], r.user, r.query.get("since"))


def patch_list(r: ApiRequest):
	return basket.rename_list(r.user, r.params["id"], r.body["name"])


def delete_list(r: ApiRequest):
	basket.delete_list(r.user, r.params["id"])
	return ApiResponse(None, 204)


def put_shopping(r: ApiRequest):
	return basket.set_shopping(r.user, r.params["id"], r.body["active"])


def put_member(r: ApiRequest):
	return basket.share(r.user, r.params["id"], r.params["account_id"], r.body["role"])


def delete_member(r: ApiRequest):
	basket.unshare(r.user, r.params["id"], r.params["account_id"])
	return ApiResponse(None, 204)


def post_items(r: ApiRequest):
	return basket.add_items(r.user, r.params["id"], r.body["items"], bool(r.body.get("allow_duplicates")))


def patch_item(r: ApiRequest):
	return basket.update_item(r.user, r.params["id"], r.body)


def delete_item(r: ApiRequest):
	basket.delete_item(r.user, r.params["id"])
	return ApiResponse(None, 204)


def clear_purchased(r: ApiRequest):
	return {"removed": basket.clear_purchased(r.user, r.params["id"])}


def get_suggestions(r: ApiRequest):
	names = basket.suggestions(r.user, r.params["id"])
	return {"names": names, "i18n": translation.of_texts(r.user, APP, "item", "name", names)}


def get_people(r: ApiRequest):
	return {"people": collab.people(APP, r.user)}


ROUTES = (
	Route(
		"GET",
		"basket/lists",
		get_lists,
		app=APP,
		summary="Lists you own or that are shared with you",
		response=result({"lists": {"type": "array", "items": LIST}, "seq": _INT}),
	),
	Route(
		"POST",
		"basket/lists",
		create_list,
		app=APP,
		status=201,
		summary="Create a list (send your own `id` to make retries safe)",
		body=obj({"id": UUID_FIELD, "name": NAME}, ("name",)),
		errors=("too_many_lists", "id_taken"),
		response=LIST,
	),
	Route(
		"GET",
		"basket/lists/{id}",
		get_list,
		app=APP,
		summary="A list with its items; with `since`, only changes after that number (deleted items as tombstones; "
		"`full` is true when the whole list was sent instead)",
		query=obj({"since": {"type": "integer", "minimum": 0}}),
		errors=("not_found",),
		response=DETAIL,
	),
	Route(
		"PATCH",
		"basket/lists/{id}",
		patch_list,
		app=APP,
		summary="Rename a list",
		body=obj({"name": NAME}, ("name",)),
		errors=("not_found", "read_only"),
		response=LIST,
	),
	Route(
		"DELETE",
		"basket/lists/{id}",
		delete_list,
		app=APP,
		status=204,
		summary="Delete a list for everyone (owner only)",
		errors=("not_found", "owner_only"),
	),
	Route(
		"PUT",
		"basket/lists/{id}/shopping",
		put_shopping,
		app=APP,
		summary="Say you are doing the shopping (the other members are told once), or stop",
		body=obj({"active": BOOLEAN}, ("active",)),
		errors=("not_found",),
		response=LIST,
	),
	Route(
		"PUT",
		"basket/lists/{id}/members/{account_id}",
		put_member,
		app=APP,
		summary="Share the list with an account of this server that can use Basket, or change its role (owner only)",
		body=obj({"role": ROLE}, ("role",)),
		errors=("not_found", "owner_only", "not_eligible", "already_owner"),
		response=LIST,
	),
	Route(
		"DELETE",
		"basket/lists/{id}/members/{account_id}",
		delete_member,
		app=APP,
		status=204,
		summary="Remove someone from the list (owner), or leave it (your own account id)",
		errors=("not_found", "owner_only"),
	),
	Route(
		"POST",
		"basket/lists/{id}/items",
		post_items,
		app=APP,
		summary="Add items with ids chosen by the client (retries and Undo are safe); an item already on the list "
		"comes back in `duplicates` unless `allow_duplicates`",
		body=obj(
			{
				"items": {
					"type": "array",
					"maxItems": 50,
					"items": obj(
						{"id": UUID_FIELD, "name": NAME, "quantity": QUANTITY, "unit": UNIT, "note": NOTE},
						("id", "name"),
					),
				},
				"allow_duplicates": BOOLEAN,
			},
			("items",),
		),
		errors=("not_found", "read_only", "too_many_items", "id_taken"),
		response=result(
			{
				"items": {"type": "array", "items": ITEM},
				"duplicates": {"type": "array"},
				"list": LIST,
				"seq": _INT,
			}
		),
	),
	Route(
		"PATCH",
		"basket/items/{id}",
		patch_item,
		app=APP,
		summary="Change an item: only the fields sent; `purchased` is a value, not a toggle",
		body=obj({"name": NAME, "quantity": QUANTITY, "unit": UNIT, "note": NOTE, "purchased": BOOLEAN}),
		errors=("not_found", "read_only"),
		response=ITEM,
	),
	Route(
		"DELETE",
		"basket/items/{id}",
		delete_item,
		app=APP,
		status=204,
		summary="Delete an item (idempotent; adding the same id again restores it)",
		errors=("not_found", "read_only"),
	),
	Route(
		"POST",
		"basket/lists/{id}/clear-purchased",
		clear_purchased,
		app=APP,
		summary="Remove the purchased items",
		errors=("not_found", "read_only"),
		response=result({"removed": _INT}),
	),
	Route(
		"GET",
		"basket/lists/{id}/suggestions",
		get_suggestions,
		app=APP,
		summary="Names often used on this list and not on it now",
		errors=("not_found",),
		response=result(
			{
				"names": {"type": "array", "items": _STR},
				"i18n": {"type": "array", "items": nullable(TEXT_VIEW)},
			},
			("names",),
		),
	),
	Route(
		"GET",
		"basket/people",
		get_people,
		app=APP,
		summary="Accounts of this server that can use Basket (to share a list)",
		response=result({"people": {"type": "array", "items": PERSON}}),
	),
)
