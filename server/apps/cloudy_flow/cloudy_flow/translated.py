"""What Core may translate in Flow (D-216): the words of tasks, projects, sprints, renamed statuses and messages."""

from __future__ import annotations

import frappe
from cloudy_core import collab
from cloudy_core.api.router import ApiError
from cloudy_core.translation import Source

from cloudy_flow import activity, flow

_PROJECTS = f"""(select id from `{flow.PROJECTS}` where deleted = 0 and owner_user in %(users)s
	union select item from `{collab.SHARE}` where app = '{flow.MEMBERS}' and user in %(users)s)"""


def _seen(alias: str) -> str:
	"""A task one of the users sees: its owner, someone it is given to, or through its project (flow._audiences)."""
	return f"""({alias}.owner_user in %(users)s or {alias}.project in {_PROJECTS} or {alias}.id in
		(select item from `{collab.SHARE}` where app = '{flow.APP}' and user in %(users)s))"""


# Only the change number moves: the record was not edited, and its `updated` time says so.


def _renumber(table: str, item: str) -> tuple[dict | None, int]:
	row = flow._by_id(table, item)
	if not row or row.get("deleted"):
		return None, 0
	seq = collab.next_seq(flow.APP)
	frappe.db.sql(f"update `{table}` set seq = %s where id = %s", (seq, item))
	return row, seq


def _task(item: str) -> None:
	row, seq = _renumber(flow.TASKS, item)
	if row:
		flow._announce(flow._audience(row, flow._given([item])[item]), seq)


def _project(item: str) -> None:
	row, seq = _renumber(flow.PROJECTS, item)
	if row:
		seen_by = flow._project_tasks(item, lock=False).values()
		flow._announce({row["owner_user"], *flow._members([item])[item]}.union(*seen_by), seq)


def _sprint(item: str) -> None:
	row, seq = _renumber(flow.SPRINTS, item)
	if row:
		flow._announce(flow._involved(row), seq)


def _status(_item: str) -> None:
	flow._statuses_changed(collab.next_seq(flow.APP))


def _message(item: str) -> None:
	found = frappe.db.sql(
		f"select task from `{activity.MESSAGES}` where id = %s and deleted_at is null", item, pluck=True
	)
	row = flow._by_id(flow.TASKS, found[0]) if found else None
	if row and not row["deleted"]:
		activity._touch(row, flow._given([row["id"]])[row["id"]], collab.next_seq(flow.APP))


def _own_message(item: str, user: str, _need: str) -> None:
	found = frappe.db.sql(
		f"select task, user from `{activity.MESSAGES}` where id = %s and kind = 'message' and deleted_at is null",
		item,
	)
	if not found:
		raise ApiError(404, "not_found", "No such message")
	flow._task(found[0][0], user, lock=False)
	if found[0][1] != user:
		raise ApiError(403, "read_only", "Only the person who wrote a message can change it")


SOURCES = (
	Source(
		"flow",
		"task",
		flow.TASKS,
		{"title": "title", "note": "note"},
		_seen("s"),
		_task,
		lambda item, user, need: flow._task(item, user, lock=False),
		hints={"title": "task", "note": "note"},
	),
	Source(
		"flow",
		"project",
		flow.PROJECTS,
		{"name": "name"},
		f"s.owner_user in %(users)s or s.id in {_PROJECTS}",
		_project,
		lambda item, user, need: flow._project(item, user, manage=True),
		hints={"name": "project name"},
	),
	Source(
		"flow",
		"sprint",
		flow.SPRINTS,
		{"name": "name"},
		"s.owner_user in %(users)s or s.created_by in %(users)s",
		_sprint,
		lambda item, user, need: flow._sprint(item, user),
		hints={"name": "work period name"},
	),
	Source(
		"flow",
		"status",
		flow.STATUSES,
		{"name": "name"},
		"1 = 1",
		_status,
		lambda item, user, need: flow._administrator(user),
		writer="null",
		created=None,
		hints={"name": "task status"},
	),
	Source(
		"flow",
		"message",
		activity.MESSAGES,
		{"text": "body"},
		f"exists (select 1 from `{flow.TASKS}` mt where mt.id = s.task and mt.deleted = 0 and {_seen('mt')})",
		_message,
		_own_message,
		writer="s.user",
		live="s.kind = 'message' and s.deleted_at is null",
		hints={"text": "message"},
	),
)
