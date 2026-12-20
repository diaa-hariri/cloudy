"""Notification centre and activity status of the signed-in user (stable API for the web and native apps).

GET    notifications                 newest first; `unread=true`, `category`, `limit`, `before` (cursor)
GET    notifications/summary         unread count (cheap; clients poll it when the socket is unavailable)
POST   notifications/read-all        mark every (or one category's) notification as read
POST   notifications/{id}/read       mark one as read / unread
POST   notifications/{id}/unread
DELETE notifications/{id}
GET    notifications/preferences     categories on or off (security cannot be switched off)
PATCH  notifications/preferences
GET    activity                      what the server is doing for this user (see cloudy_core.activity)
"""

from __future__ import annotations

from cloudy_core import activity, notifications
from cloudy_core.api.router import ApiError, ApiRequest, ApiResponse, Route
from cloudy_core.api.schema import BOOLEAN, obj, string

CATEGORY = {"type": "string", "enum": list(notifications.CATEGORIES)}


def _not_found():
	return ApiError(404, "not_found", "Not found")


def list_notifications(r: ApiRequest):
	q = r.query
	return notifications.list_for(
		r.user,
		limit=int(q.get("limit") or 30),
		before=q.get("before"),
		unread_only=bool(q.get("unread")),
		category=q.get("category"),
	)


def summary(r: ApiRequest):
	return {"unread": notifications.unread_count(r.user)}


def read_all(r: ApiRequest):
	notifications.read_all(r.user, (r.body or {}).get("category"))
	return {"unread": notifications.unread_count(r.user)}


def mark(read: bool):
	def handler(r: ApiRequest):
		view = notifications.set_read(r.user, r.params["id"], read)
		if view is None:
			raise _not_found()
		return view

	return handler


def remove(r: ApiRequest):
	if not notifications.delete(r.user, r.params["id"]):
		raise _not_found()
	return ApiResponse(None, 204)


def get_preferences(r: ApiRequest):
	return _preferences_view(notifications.preferences(r.user), r.user)


def update_preferences(r: ApiRequest):
	return _preferences_view(notifications.set_preferences(r.user, r.body.get("categories") or {}), r.user)


def _preferences_view(prefs: dict, user: str) -> dict:
	# `available`: the categories that can receive notifications today, in display order.
	return {
		"categories": prefs,
		"always_on": sorted(notifications.ALWAYS_ON),
		"available": notifications.available_categories(user),
	}


def get_activity(r: ApiRequest):
	return activity.for_user(r.user)


ROUTES = (
	Route(
		"GET",
		"notifications",
		list_notifications,
		query=obj(
			{
				"limit": {"type": "integer", "minimum": 1, "maximum": 100},
				"before": string(1, 120),
				"unread": BOOLEAN,
				"category": CATEGORY,
			}
		),
		summary="The signed-in user's notifications, newest first",
	),
	Route("GET", "notifications/summary", summary, summary="Number of unread notifications"),
	Route(
		"POST",
		"notifications/read-all",
		read_all,
		body=obj({"category": CATEGORY}),
		summary="Mark every notification (or one category's) as read",
	),
	Route(
		"POST",
		"notifications/{id}/read",
		mark(True),
		summary="Mark a notification as read",
		errors=("not_found",),
	),
	Route(
		"POST",
		"notifications/{id}/unread",
		mark(False),
		summary="Mark a notification as unread",
		errors=("not_found",),
	),
	Route(
		"DELETE",
		"notifications/{id}",
		remove,
		status=204,
		summary="Delete a notification",
		errors=("not_found",),
	),
	Route("GET", "notifications/preferences", get_preferences, summary="Notification categories on or off"),
	Route(
		"PATCH",
		"notifications/preferences",
		update_preferences,
		body=obj({"categories": obj({c: BOOLEAN for c in notifications.CATEGORIES})}, ("categories",)),
		summary="Switch notification categories on or off",
	),
	Route("GET", "activity", get_activity, summary="Server-side work in progress for the signed-in user"),
)
