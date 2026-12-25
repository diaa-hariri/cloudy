"""Flow API (D-206). Every route belongs to the app: refused while Flow is off or without its role, and limited to
the account's own rows. Titles and notes travel in bodies only, never in addresses, which servers log."""

from __future__ import annotations

from cloudy_core.api.router import ApiRequest, ApiResponse, Route
from cloudy_core.api.schema import BOOLEAN, nullable, obj, result, string
from cloudy_core.api.translation import translatable

from cloudy_flow import activity, flow

APP = "flow"
UUID_FIELD = {"type": "string", "format": "uuid"}
LINK = {**UUID_FIELD, "nullable": True}
DATE = {"type": "string", "pattern": r"\d{4}-\d{2}-\d{2}"}
OPTIONAL_DATE = {**DATE, "nullable": True}
NAME = string(1, 140)
SPRINT_NAME = {**string(0, 140), "nullable": True}
COLOR = {"type": "string", "enum": list(flow.COLORS)}
ZONE = string(1, 64)
STATUS_ID = {"type": "string", "pattern": r"[a-z0-9-]{1,36}", "minLength": 1, "maxLength": 36}
IDS = {"type": "array", "maxItems": 1000, "items": UUID_FIELD}
MEMBERS = {"type": "array", "maxItems": 50, "items": UUID_FIELD}
TASK_FIELDS = {
	"title": string(1, 300),
	"note": {**string(0, 5000), "nullable": True},
	"project": LINK,
	"sprint": LINK,
	"scheduled_on": OPTIONAL_DATE,
	"day_on": OPTIONAL_DATE,
	"assignees": {"type": "array", "maxItems": 50, "items": UUID_FIELD},
	"priority": {"type": "integer", "minimum": 0, "maximum": 2},
	"status": STATUS_ID,
	"done": BOOLEAN,
	"done_at": {**string(0, 40), "nullable": True},  # with `done`: when it was completed on the device
}

_STR = {"type": "string"}
_INT = {"type": "integer"}
PERSON = result({"id": _STR, "name": _STR, "initials": _STR})
ASSIGNEE = result({"id": _STR, "name": _STR, "initials": _STR, "me": BOOLEAN})
TASK = translatable(
	result(
		{
			"id": _STR,
			"title": _STR,
			"note": nullable(_STR),
			"project": nullable(_STR),
			"sprint": nullable(_STR),
			"in_other_sprint": BOOLEAN,
			"scheduled_on": nullable(_STR),
			"day_on": nullable(_STR),
			"priority": _INT,
			"status": _STR,
			"open_status": _STR,
			"messages": _INT,
			"activity": _INT,
			"mine": BOOLEAN,
			"owner": nullable(PERSON),
			"assignees": {"type": "array", "items": ASSIGNEE},
			"done_at": nullable(_STR),
			"created_at": _STR,
			"updated_at": _STR,
			"seq": _INT,
			"deleted": BOOLEAN,
		}
	)
)
PROJECT = translatable(
	result(
		{
			"id": _STR,
			"name": _STR,
			"color": COLOR,
			"archived": BOOLEAN,
			"access": {"type": "string", "enum": ["full", "limited"]},
			"mine": BOOLEAN,
			"manage": BOOLEAN,
			"owner": nullable(PERSON),
			"members": {"type": "array", "items": ASSIGNEE},
			"created_at": _STR,
			"seq": _INT,
			"deleted": BOOLEAN,
		}
	)
)
SPRINT = translatable(
	result(
		{
			"id": _STR,
			"number": _INT,
			"name": nullable(_STR),
			"starts_on": _STR,
			"ends_on": _STR,
			"time_zone": _STR,
			"ends_at": _STR,
			"state": {"type": "string", "enum": ["draft", "active", "ended"]},
			"person": nullable(PERSON),
			"by": nullable(PERSON),
			"manage": BOOLEAN,
			"closed_at": nullable(_STR),
			"closed_by": nullable({"type": "string", "enum": ["auto", "manual"]}),
			"total": nullable(_INT),
			"done": nullable(_INT),
			"seq": _INT,
			"deleted": BOOLEAN,
		}
	)
)
HOLDING = result(
	{
		"sprint": nullable(SPRINT),
		"person": nullable(PERSON),
		"state": {"type": "string", "enum": ["draft", "active"]},
		"tasks": _INT,
	}
)
STATUSES = {
	"type": "array",
	"items": translatable(result({"id": _STR, "name": nullable(_STR), "color": COLOR})),
}
STATUS_LIST = result({"statuses": STATUSES})
CHANGES = result(
	{
		"tasks": {"type": "array", "items": TASK},
		"projects": {"type": "array", "items": PROJECT},
		"sprints": {"type": "array", "items": SPRINT},
		"statuses": STATUSES,
		"full": BOOLEAN,
		"seq": _INT,
	}
)
RESULT = result(
	{
		"sprint": SPRINT,
		"tasks": {
			"type": "array",
			"items": translatable(
				result(
					{
						"id": _STR,
						"title": _STR,
						"project_name": nullable(_STR),
						"project_color": nullable(_STR),
						"done": BOOLEAN,
						"done_at": nullable(_STR),
						"open": BOOLEAN,
					}
				)
			),
		},
	}
)

FILE = result(
	{
		"id": _STR,
		"filename": _STR,
		"content_type": _STR,
		"size": _INT,
		"width": nullable(_INT),
		"height": nullable(_INT),
		"thumb": nullable(_STR),
		"preview": nullable(_STR),
		"doc": nullable(_STR),
		"preparing": BOOLEAN,
	}
)
ENTRY = translatable(
	result(
		{
			"id": _STR,
			"kind": {
				"type": "string",
				"enum": ["message", "status", "done", "reopened", "assigned", "unassigned"],
			},
			"author": ASSIGNEE,
			"text": nullable(_STR),
			"at": _STR,
			"seq": _INT,
			"status": nullable(_STR),
			"status_name": nullable(_STR),
			"people": {"type": "array", "items": ASSIGNEE},
			"attachments": {"type": "array", "items": FILE},
		}
	)
)


def get_changes(r: ApiRequest):
	return flow.changes(r.user, r.query.get("since"))


def get_people(r: ApiRequest):
	return flow.people(r.user)


def get_summary(r: ApiRequest):
	return flow.summary(r.user, r.query["day"])


def post_task(r: ApiRequest):
	return ApiResponse(flow.create_task(r.user, r.body), 201)


def patch_task(r: ApiRequest):
	return flow.update_task(r.user, r.params["id"], r.body)


def delete_task(r: ApiRequest):
	flow.set_deleted(r.user, r.params["id"], True)
	return ApiResponse(None, 204)


def restore_task(r: ApiRequest):
	return flow.set_deleted(r.user, r.params["id"], False)


def search(r: ApiRequest):
	return flow.search_tasks(r.user, r.body)


def post_project(r: ApiRequest):
	return ApiResponse(flow.create_project(r.user, r.body), 201)


def patch_project(r: ApiRequest):
	return flow.update_project(r.user, r.params["id"], r.body)


def get_project_sprints(r: ApiRequest):
	return flow.project_sprints(r.user, r.params["id"])


def delete_project(r: ApiRequest):
	flow.delete_project(r.user, r.params["id"])
	return ApiResponse(None, 204)


def post_sprint(r: ApiRequest):
	return ApiResponse(flow.create_sprint(r.user, r.body), 201)


def patch_sprint(r: ApiRequest):
	return flow.update_sprint(r.user, r.params["id"], r.body)


def delete_sprint(r: ApiRequest):
	flow.delete_sprint(r.user, r.params["id"])
	return ApiResponse(None, 204)


def post_sprint_tasks(r: ApiRequest):
	return flow.set_sprint_tasks(r.user, r.params["id"], r.body.get("add", []), r.body.get("remove", []))


def start(r: ApiRequest):
	return flow.start_sprint(r.user, r.params["id"], r.body)


def end(r: ApiRequest):
	return flow.end_sprint(r.user, r.params["id"])


def get_result(r: ApiRequest):
	return flow.sprint_result(r.user, r.params["id"])


def get_activity(r: ApiRequest):
	return activity.entries(
		r.user, r.params["id"], r.query.get("before"), r.query.get("limit") or 50, r.query.get("kind")
	)


def post_message(r: ApiRequest):
	return ApiResponse(activity.post(r.user, r.params["id"], r.body), 201)


def delete_message(r: ApiRequest):
	activity.set_deleted(r.user, r.params["id"], r.params["message"], True)
	return ApiResponse(None, 204)


def restore_message(r: ApiRequest):
	activity.set_deleted(r.user, r.params["id"], r.params["message"], False)
	return ApiResponse(None, 204)


def post_file(r: ApiRequest):
	return activity.start_file(r.user, r.params["id"], r.body)


def delete_file(r: ApiRequest):
	activity.discard_file(r.user, r.params["id"])
	return ApiResponse(None, 204)


def download_file(r: ApiRequest):
	return activity.download(r.user, r.params["id"], bool((r.body or {}).get("attachment")))


def file_content(r: ApiRequest):
	link = activity.download(r.user, r.params["id"], r.query.get("attachment") == "1")
	return ApiResponse(None, 302, {"Location": link["url"], "Cache-Control": "no-store"})


def post_status(r: ApiRequest):
	return ApiResponse(flow.create_status(r.user, r.body), 201)


def patch_status(r: ApiRequest):
	return flow.update_status(r.user, r.params["id"], r.body)


def delete_status(r: ApiRequest):
	return flow.delete_status(r.user, r.params["id"])


def order_statuses(r: ApiRequest):
	return flow.order_statuses(r.user, r.body["ids"])


ROUTES = (
	Route(
		"GET",
		"flow/changes",
		get_changes,
		app=APP,
		summary="The tasks and sprints you see (open, or completed in the last 14 days); with `since`, only what "
		"changed after that number, deletions included (`full` is true when everything was sent instead). "
		"`projects` is always the whole list: what is not in it is gone. Tasks of an archived project are not sent: "
		"`flow/tasks/search` with its `project` reads them. They come again once it is brought back",
		query=obj({"since": {"type": "integer", "minimum": 0}}),
		response=CHANGES,
	),
	Route(
		"GET",
		"flow/people",
		get_people,
		app=APP,
		summary="The people who can be given a task (you first), and whether you may prepare sprints for them",
		response=result({"people": {"type": "array", "items": PERSON}, "plan_for_others": BOOLEAN}),
	),
	Route(
		"GET",
		"flow/summary",
		get_summary,
		app=APP,
		summary="My Day in three numbers, for Home: open, done, and unfinished from earlier days",
		query=obj({"day": DATE}, ("day",)),
		response=result({"open": _INT, "done": _INT, "earlier": _INT}),
	),
	Route(
		"POST",
		"flow/tasks",
		post_task,
		app=APP,
		status=201,
		summary="Create a task with your own `id` (retries are safe). A project, person or sprint no longer possible is "
		"left out",
		body=obj({"id": UUID_FIELD, **TASK_FIELDS}, ("id", "title")),
		errors=("id_taken", "too_many_tasks"),
		response=TASK,
	),
	Route(
		"PATCH",
		"flow/tasks/{id}",
		patch_task,
		app=APP,
		summary="Change a task: only the fields sent; `done` is a value, not a toggle",
		body=obj(TASK_FIELDS),
		errors=(
			"not_found",
			"read_only",
			"not_eligible",
			"sprint_ended",
			"sprint_of_another",
			"task_in_sprint",
			"project_archived",
		),
		response=TASK,
	),
	Route(
		"DELETE",
		"flow/tasks/{id}",
		delete_task,
		app=APP,
		status=204,
		summary="Delete a task you wrote (idempotent; it can be restored for 30 days)",
		errors=("not_found", "read_only"),
	),
	Route(
		"POST",
		"flow/tasks/{id}/restore",
		restore_task,
		app=APP,
		summary="Bring a deleted task back as it was",
		errors=("not_found", "read_only"),
		response=TASK,
	),
	Route(
		"POST",
		"flow/tasks/search",
		search,
		app=APP,
		summary="Completed, recently deleted or unfinished (`open`) tasks, the latest first; `next` is the `after` of the next "
		"page. Those of an archived project are listed only with its `project`",
		body=obj(
			{
				"state": {"type": "string", "enum": ["done", "deleted", "open"]},
				"text": string(0, 200),
				"project": UUID_FIELD,
				"after": string(1, 80),
				"limit": {"type": "integer", "minimum": 1, "maximum": 100},
			},
			("state",),
		),
		response=result({"tasks": {"type": "array", "items": TASK}, "next": nullable(_STR)}),
	),
	Route(
		"POST",
		"flow/projects",
		post_project,
		app=APP,
		status=201,
		summary="Create a project with your own `id` (without `color`, the least used one). Its `members` see all its tasks; "
		"someone no longer eligible is left out",
		body=obj({"id": UUID_FIELD, "name": NAME, "color": COLOR, "members": MEMBERS}, ("id", "name")),
		errors=("id_taken", "too_many_projects"),
		response=PROJECT,
	),
	Route(
		"PATCH",
		"flow/projects/{id}",
		patch_project,
		app=APP,
		summary="Rename, recolour, archive or reopen a project, or set its `members`: its owner, or an administrator who "
		"is a member. Someone taken out keeps the tasks they own or were given. Not archived while one of its tasks is in "
		"a sprint being prepared or running (`project_in_sprint`)",
		body=obj({"name": NAME, "color": COLOR, "archived": BOOLEAN, "members": MEMBERS}),
		errors=("not_found", "read_only", "not_eligible", "project_in_sprint"),
		response=PROJECT,
	),
	Route(
		"GET",
		"flow/projects/{id}/sprints",
		get_project_sprints,
		app=APP,
		summary="The open sprints holding tasks of a project: it is archived once there is none. `sprint` is null for one "
		"you do not see",
		errors=("not_found", "read_only"),
		response=result({"sprints": {"type": "array", "items": HOLDING}}),
	),
	Route(
		"DELETE",
		"flow/projects/{id}",
		delete_project,
		app=APP,
		status=204,
		summary="Delete a project of yours; its tasks stay with their owners, without a project",
		errors=("not_found", "read_only"),
	),
	Route(
		"POST",
		"flow/sprints",
		post_sprint,
		app=APP,
		status=201,
		summary="Prepare a sprint with your own `id`; `person` (administrators): the account it is for",
		body=obj(
			{
				"id": UUID_FIELD,
				"name": SPRINT_NAME,
				"starts_on": DATE,
				"ends_on": DATE,
				"time_zone": ZONE,
				"person": LINK,
			},
			("id", "starts_on", "ends_on", "time_zone"),
		),
		errors=("id_taken", "admin_required", "not_eligible", "too_many_sprints"),
		response=SPRINT,
	),
	Route(
		"PATCH",
		"flow/sprints/{id}",
		patch_sprint,
		app=APP,
		summary="Rename a sprint or change its dates (a running one: its last day only)",
		body=obj({"name": SPRINT_NAME, "starts_on": DATE, "ends_on": DATE, "time_zone": ZONE}),
		errors=("not_found", "read_only", "sprint_ended", "sprint_started"),
		response=SPRINT,
	),
	Route(
		"DELETE",
		"flow/sprints/{id}",
		delete_sprint,
		app=APP,
		status=204,
		summary="Drop a sprint that has not started; its tasks stay",
		errors=("not_found", "read_only", "sprint_started"),
	),
	Route(
		"POST",
		"flow/sprints/{id}/tasks",
		post_sprint_tasks,
		app=APP,
		summary="Put tasks in a sprint that has not ended, and take others out; refused as a whole when one is already "
		"in another open sprint or is not done by the person the sprint is for",
		body=obj({"add": IDS, "remove": IDS}),
		errors=(
			"not_found",
			"read_only",
			"sprint_ended",
			"sprint_of_another",
			"task_in_sprint",
			"project_archived",
		),
		response=CHANGES,
	),
	Route(
		"POST",
		"flow/sprints/{id}/start",
		start,
		app=APP,
		summary="Start the sprint today; it ends by itself at midnight after `ends_on` in `time_zone`",
		body=obj({"ends_on": DATE, "time_zone": ZONE}),
		errors=("not_found", "sprint_ended"),
		response=SPRINT,
	),
	Route(
		"POST",
		"flow/sprints/{id}/end",
		end,
		app=APP,
		summary="End the running sprint now and return its result",
		errors=("not_found", "sprint_not_started"),
		response=RESULT,
	),
	Route(
		"GET",
		"flow/sprints/{id}/result",
		get_result,
		app=APP,
		summary="What an ended sprint contained when it ended; it never changes (`open`: the task still is)",
		errors=("not_found", "sprint_not_ended"),
		response=RESULT,
	),
	Route(
		"GET",
		"flow/tasks/{id}/activity",
		get_activity,
		app=APP,
		summary="What was written about a task and what happened to it, oldest first: the latest `limit` entries, or "
		"those before an entry's `seq`; with `kind`, only the messages or only what happened",
		query=obj(
			{
				"before": {"type": "integer", "minimum": 1},
				"limit": {"type": "integer", "minimum": 1, "maximum": 200},
				"kind": {"type": "string", "enum": ["message", "event"]},
			}
		),
		errors=("not_found",),
		response=result({"entries": {"type": "array", "items": ENTRY}, "more": BOOLEAN}),
	),
	Route(
		"POST",
		"flow/tasks/{id}/messages",
		post_message,
		app=APP,
		status=201,
		summary="Write to the people of a task, with your own `id` (retries are safe) and files already uploaded",
		body=obj(
			{
				"id": UUID_FIELD,
				"text": {**string(0, 5000), "nullable": True},
				"attachments": {"type": "array", "maxItems": activity.MAX_FILES, "items": UUID_FIELD},
			},
			("id",),
		),
		errors=("not_found", "id_taken", "attachment_not_ready", "too_many_messages"),
		response=ENTRY,
	),
	Route(
		"DELETE",
		"flow/tasks/{id}/messages/{message}",
		delete_message,
		app=APP,
		status=204,
		summary="Delete a message you wrote, for everybody (idempotent; it can be restored for 30 days)",
		errors=("not_found", "read_only"),
	),
	Route(
		"POST",
		"flow/tasks/{id}/messages/{message}/restore",
		restore_message,
		app=APP,
		status=204,
		summary="Bring back a message you deleted",
		errors=("not_found", "read_only"),
	),
	Route(
		"POST",
		"flow/tasks/{id}/attachments",
		post_file,
		app=APP,
		summary="Send a file for a message, with your own `id`: a transfer ticket, or `completed` when Cloudy has it",
		body=obj(
			{
				"id": UUID_FIELD,
				"filename": string(1, 255),
				"size": {"type": "integer", "minimum": 1, "maximum": 1 << 50},
				"content_type": string(0, 140),
				"sha256": {"type": "string", "pattern": r"[0-9a-f]{64}", "minLength": 64, "maxLength": 64},
			},
			("id", "filename", "size"),
		),
		errors=("not_found", "id_taken", "quota_exceeded", "file_too_large", "too_many_uploads"),
	),
	Route(
		"DELETE",
		"flow/attachments/{id}",
		delete_file,
		app=APP,
		status=204,
		summary="Drop a file you sent before its message was (idempotent)",
	),
	Route(
		"POST",
		"flow/attachments/{id}/download",
		download_file,
		app=APP,
		summary="A link to a file of a task you see, checked again whenever it is used",
		body=obj({"attachment": BOOLEAN}),
		errors=("not_found",),
	),
	Route(
		"GET",
		"flow/attachments/{id}/content",
		file_content,
		app=APP,
		status=302,
		summary="Redirect to a fresh link, for a picture, a film or a sound",
		query=obj({"attachment": {"type": "string", "enum": ["1"]}}),
		errors=("not_found",),
	),
	Route(
		"POST",
		"flow/statuses",
		post_status,
		app=APP,
		status=201,
		summary="Administrators: add a status, with your own `id`",
		body=obj({"id": UUID_FIELD, "name": string(1, 60), "color": COLOR}, ("id", "name", "color")),
		errors=("admin_required", "too_many_statuses"),
		response=STATUS_LIST,
	),
	Route(
		"POST",
		"flow/statuses/order",
		order_statuses,
		app=APP,
		summary="Administrators: the statuses in their new order",
		body=obj({"ids": {"type": "array", "maxItems": 100, "items": STATUS_ID}}, ("ids",)),
		errors=("admin_required",),
		response=STATUS_LIST,
	),
	Route(
		"PATCH",
		"flow/statuses/{id}",
		patch_status,
		app=APP,
		summary="Administrators: rename or recolour a status (no name: one of the first six takes its own again)",
		body=obj({"name": {**string(0, 60), "nullable": True}, "color": COLOR}),
		errors=("admin_required", "not_found"),
		response=STATUS_LIST,
	),
	Route(
		"DELETE",
		"flow/statuses/{id}",
		delete_status,
		app=APP,
		summary="Administrators: remove a status; its tasks go back to To Do",
		errors=("admin_required", "status_required"),
		response=STATUS_LIST,
	),
)
