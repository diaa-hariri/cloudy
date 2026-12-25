"""Flow: tasks, projects and sprints for one person and their family (D-206, D-207).

A task belongs to the account that wrote it and can be given to several people of this server, its owner among them or
not (`owner_does`); given to nobody, its owner does it. There is one row, whoever does it: completed by one, it is
completed for all. Access is Agenda's: the people who can use the app (`collab.eligible_user`) and a share on the task
(`collab`, role "editor"). They can change what the task says and complete it; its project, who does it and deleting
it stay with its owner. They never see the owner's projects, and nothing else of the owner's.

A sprint belongs to the person who does its work, and holds only tasks that person does. An administrator can prepare
one for somebody else: they then manage and follow it, with tasks they gave that person and no others. Several
sprints can run together; a task is in one sprint at most, by construction (`flow_task.sprint` is one column, written
under the row's lock), and is never taken out of an open sprint by adding it to another. Someone who may see a task but
not its sprint only learns that it is in one.

Clients may be offline: they choose the ids (UUIDs), so a
retried creation finds what it already made; "done" is a value, never toggled; only the fields sent change, and the
last write received wins per field. Every change takes a number from `collab.next_seq("flow")`: `changes(since)`
returns what changed after it, deletions included (kept 30 days, during which a task can be restored; older cursors
get everything again).

A task's status (`flow_status`, one list for the whole server, kept by its administrators) says where the work stands
while it is open. "Completed" is not stored: it is `done_at`, the only thing sprints count, so the two never disagree,
and the status kept underneath is the one a reopened task returns to. What people write to each other about a task is
in `activity`.

A task's own date (`scheduled_on`) and the day it was put in My Day (`day_on`) are separate.

A sprint ends at midnight after its last day, in the time zone it was started in. Every read and write closes an
overdue sprint first, so its result is what was true at midnight, however late the scheduled job runs. The result is
a copy (`flow_sprint_result`) and is never recalculated; the tasks themselves do not change.
"""

from __future__ import annotations

import datetime as dt
import re

import frappe
from cloudy_core import collab, translation
from cloudy_core.api.router import ApiError
from cloudy_core.apps import when_enabled
from cloudy_core.collab import utc_iso, utcnow
from cloudy_core.timeutil import utc_to_wall, valid_zone, wall_to_utc

APP = "flow"
TASKS = "flow_task"
PROJECTS = "flow_project"
SPRINTS = "flow_sprint"
RESULTS = "flow_sprint_result"
STATUSES = "flow_status"
PERSONS = "flow_person"
COLORS = ("orange", "blue", "violet", "teal", "yellow", "pink", "cyan", "slate")
MAX_TASKS = 10_000  # not completed
# The statuses every server starts with, in order. Unnamed: the apps name them in each person's language, until an
# administrator renames them. The first and the last always exist.
TODO, DONE = "todo", "done"
DEFAULT_STATUSES = (
	(TODO, "slate"),
	("doing", "blue"),
	("waiting", "yellow"),
	("hold", "violet"),
	("blocked", "orange"),
	(DONE, "teal"),
)
MAX_STATUSES = 30
MAX_PROJECTS = 200
MAX_SPRINT_DAYS = 92
MAX_SPRINTS = 30  # open, for each person who manages them
TOMBSTONE_DAYS = 30
RECENT_DAYS = 14  # completed tasks sent with everything else; older ones are read in pages
MEMBERS = "flow_project"  # the shares of projects, apart from those of tasks: ids are chosen by devices
FLOOR_KEY = "cloudy_flow_tombstone_floor"
EVENT = "flow_changed"
# Tasks of an archived project rest with it, out of every working view and count. Nothing is written on the tasks
# themselves, so bringing the project back brings them back as they were. None of them is in an open sprint: archiving
# waits until those are ended or the tasks taken out (_open_sprints), and no sprint takes them afterwards (_resting).
ACTIVE = (
	f"not exists (select 1 from `{PROJECTS}` ap where ap.id = project and ap.archived = 1 and ap.deleted = 0)"
)


def ensure_tables() -> None:
	frappe.db.sql_ddl(
		f"""create table if not exists `{PROJECTS}` (
			id char(36) character set ascii not null primary key,
			owner_user varchar(140) not null,
			name varchar(140) not null,
			color varchar(8) character set ascii not null,
			archived tinyint not null default 0,
			archive_seq bigint unsigned not null default 0,
			created datetime(6) not null,
			updated datetime(6) not null,
			seq bigint unsigned not null,
			deleted tinyint not null default 0,
			key owner_seq (owner_user, seq)
		) engine=InnoDB default charset=utf8mb4 collate=utf8mb4_unicode_ci"""
	)
	frappe.db.sql_ddl(
		f"""create table if not exists `{TASKS}` (
			id char(36) character set ascii not null primary key,
			owner_user varchar(140) not null,
			title varchar(300) not null,
			note text null,
			project char(36) character set ascii null,
			sprint char(36) character set ascii null,
			scheduled_on date null,
			day_on date null,
			owner_does tinyint not null default 0,
			priority tinyint not null default 0,
			status varchar(36) character set ascii null,
			messages int unsigned not null default 0,
			activity bigint unsigned not null default 0,
			done_at datetime(6) null,
			created datetime(6) not null,
			updated datetime(6) not null,
			seq bigint unsigned not null,
			deleted tinyint not null default 0,
			key owner_seq (owner_user, seq),
			key owner_done (owner_user, deleted, done_at),
			key sprint (sprint),
			key project (project)
		) engine=InnoDB default charset=utf8mb4 collate=utf8mb4_unicode_ci"""
	)
	# `owner_user` does the work; `created_by` is the administrator who prepared it for them (null: themselves).
	# `open_slot` is "active" or "draft" while the sprint is one, then null.
	frappe.db.sql_ddl(
		f"""create table if not exists `{SPRINTS}` (
			id char(36) character set ascii not null primary key,
			owner_user varchar(140) not null,
			number int unsigned not null,
			name varchar(140) null,
			starts_on date not null,
			ends_on date not null,
			time_zone varchar(64) character set ascii not null,
			ends_at datetime(6) not null,
			state varchar(8) character set ascii not null,
			open_slot varchar(8) character set ascii null,
			created_by varchar(140) null,
			closed_at datetime(6) null,
			closed_by varchar(8) character set ascii null,
			total int unsigned null,
			done int unsigned null,
			created datetime(6) not null,
			updated datetime(6) not null,
			seq bigint unsigned not null,
			deleted tinyint not null default 0,
			key owner_seq (owner_user, seq),
			key creator (created_by),
			key due (open_slot, ends_at)
		) engine=InnoDB default charset=utf8mb4 collate=utf8mb4_unicode_ci"""
	)
	frappe.db.sql_ddl(
		f"""create table if not exists `{RESULTS}` (
			sprint char(36) character set ascii not null,
			task char(36) character set ascii not null,
			title varchar(300) not null,
			project_name varchar(140) null,
			project_color varchar(8) character set ascii null,
			done tinyint not null,
			done_at datetime(6) null,
			primary key (sprint, task)
		) engine=InnoDB default charset=utf8mb4 collate=utf8mb4_unicode_ci"""
	)
	# What another person keeps about a task given to them (its place in their own My Day), and since which change
	# they no longer see it (`left_seq`), so that their devices forget it. Access itself is the share (collab).
	frappe.db.sql_ddl(
		f"""create table if not exists `{PERSONS}` (
			item char(36) character set ascii not null,
			user varchar(140) not null,
			kind varchar(6) character set ascii not null,
			day_on date null,
			left_seq bigint unsigned null,
			left_at datetime(6) null,
			primary key (item, user),
			key user_left (user, left_seq)
		) engine=InnoDB default charset=utf8mb4 collate=utf8mb4_unicode_ci"""
	)
	# Tables made before several sprints could run together (Development, 24 December 2026).
	if frappe.db.sql(f"show index from `{SPRINTS}` where Key_name = 'one_open'"):
		frappe.db.sql_ddl(
			f"""alter table `{SPRINTS}` add column if not exists created_by varchar(140) null after open_slot,
			add key if not exists creator (created_by), drop key one_open"""
		)
	# Tables made before archiving a project put its tasks away (Development, 25 December 2026).
	if not frappe.db.sql(f"show columns from `{PROJECTS}` like 'archive_seq'"):
		frappe.db.sql_ddl(
			f"alter table `{PROJECTS}` add column archive_seq bigint unsigned not null default 0 after archived"
		)
	# Tables made before a task could be given to several people (Development, 25 December 2026).
	if not frappe.db.sql(f"show columns from `{TASKS}` like 'owner_does'"):
		frappe.db.sql_ddl(
			f"alter table `{TASKS}` add column owner_does tinyint not null default 0 after day_on"
		)
	# Tables made before tasks had a status and a conversation (Development, 25 December 2026).
	if not frappe.db.sql(f"show columns from `{TASKS}` like 'activity'"):
		frappe.db.sql_ddl(
			f"""alter table `{TASKS}` add column status varchar(36) character set ascii null after priority,
			add column messages int unsigned not null default 0 after status,
			add column activity bigint unsigned not null default 0 after messages"""
		)
	frappe.db.sql_ddl(
		f"""create table if not exists `{STATUSES}` (
			id varchar(36) character set ascii not null primary key,
			name varchar(60) null,
			color varchar(8) character set ascii not null,
			position int not null,
			deleted tinyint not null default 0
		) engine=InnoDB default charset=utf8mb4 collate=utf8mb4_unicode_ci"""
	)
	for n, (status, color) in enumerate(DEFAULT_STATUSES):  # one an administrator removed stays removed
		frappe.db.sql(
			f"insert ignore into `{STATUSES}` (id, color, position) values (%s, %s, %s)", (status, color, n)
		)
	from cloudy_flow import activity

	activity.ensure_tables()


# --- helpers ---------------------------------------------------------------------------------------------


def _invalid(field: str, message: str) -> ApiError:
	return ApiError(400, "validation_error", message, field=field)


def _line(value: str, field: str, limit: int) -> str:
	value = re.sub(r"\s+", " ", value or "").strip()
	if not value:
		raise _invalid(field, "Some text is required")
	return value[:limit]


def _note(value: str | None) -> str | None:
	return (value or "").strip() or None


def _date(value: str | None, field: str) -> dt.date | None:
	if value is None:
		return None
	try:
		day = dt.date.fromisoformat(value)
	except ValueError:
		raise _invalid(field, "Not a date") from None
	if not 1970 <= day.year <= 2200:
		raise _invalid(field, "Not a date")
	return day


def _by_id(table: str, item_id: str, lock: bool = True) -> dict | None:
	rows = frappe.db.sql(
		f"select * from `{table}` where id = %s {'for update' if lock else ''}", item_id, as_dict=True
	)
	return rows[0] if rows else None


def _update(table: str, item_id: str, values: dict, seq: int) -> None:
	values = {**values, "seq": seq, "updated": utcnow()}
	sets = ", ".join(f"`{k}` = %s" for k in values)
	frappe.db.sql(f"update `{table}` set {sets} where id = %s", (*values.values(), item_id))


def _insert(table: str, values: dict) -> None:
	names = ", ".join(f"`{k}`" for k in values)
	frappe.db.sql(
		f"insert into `{table}` ({names}) values ({', '.join(['%s'] * len(values))})", tuple(values.values())
	)


def _announce(users, seq: int) -> None:
	for user in {users} if isinstance(users, str) else set(users):
		frappe.publish_realtime(EVENT, {"seq": seq}, user=user, after_commit=True)


# --- people ----------------------------------------------------------------------------------------------


def planner(user: str) -> bool:
	"""May prepare sprints for others: an administrator, with the two-factor requirement met."""
	from cloudy_core.api.router import admin_needs_two_factor, is_admin

	return is_admin(user) and not admin_needs_two_factor(user)


def people(user: str) -> dict:
	return {"people": collab.people(APP, user), "plan_for_others": planner(user)}


def _person(account_id: str) -> str:
	"""The user behind an account that can use Flow now."""
	try:
		return collab.eligible_user(APP, account_id)
	except ApiError:
		raise ApiError(409, "not_eligible", "This person cannot use Flow on this server") from None


def _given(ids, app: str = APP) -> dict[str, list[str]]:
	"""task -> the people it is given to, besides its owner, in the order they were chosen."""
	return {item: [x["user"] for x in shares] for item, shares in collab.shares(app, list(ids)).items()}


def _members(ids) -> dict[str, list[str]]:
	"""project -> its members, besides its owner."""
	return _given(ids, MEMBERS)


def _new_id(table: str, item_id: str, user: str) -> dict | None:
	"""The person's own row when a creation is repeated. Any other use of the id, in Flow, is refused."""
	existing = _by_id(table, item_id)
	author = existing and (existing.get("created_by") or existing["owner_user"])
	if (existing and author != user) or any(
		_by_id(other, item_id, lock=False) for other in (TASKS, PROJECTS, SPRINTS) if other != table
	):
		raise ApiError(409, "id_taken", "This id is already used", field="id")
	return existing


def _doers(row: dict, others) -> set[str]:
	"""Who does the task: those chosen; its owner when nobody is."""
	return set(others) | ({row["owner_user"]} if row["owner_does"] or not others else set())


def _audiences(rows: list[dict], given: dict[str, list[str]] | None = None) -> dict[str, set[str]]:
	"""task -> everyone who sees it: its owner, those it is given to, and the owner and members of its project."""
	given = _given([r["id"] for r in rows]) if given is None else given
	of_project: dict[str, set[str]] = {}
	if linked := tuple({r["project"] for r in rows if r["project"]}):
		members = _members(linked)
		for project, owner in frappe.db.sql(
			f"select id, owner_user from `{PROJECTS}` where id in %s and deleted = 0", (linked,)
		):
			of_project[project] = {owner, *members[project]}
	return {r["id"]: {r["owner_user"], *given[r["id"]]} | of_project.get(r["project"], set()) for r in rows}


def _audience(row: dict, others: list[str]) -> set[str]:
	return _audiences([row], {row["id"]: others})[row["id"]]


def _seen_through_projects(user: str) -> tuple[str, ...]:
	"""The projects this person sees whole: their own, and those they are a member of."""
	return tuple(
		frappe.db.sql(
			f"select id from `{PROJECTS}` where deleted = 0 and (owner_user = %s or id in %s)",
			(user, tuple(collab.shared_with(MEMBERS, user)) or ("",)),
			pluck=True,
		)
	) or ("",)


def _settle(before: dict[str, set[str]], seq: int) -> set[str]:
	"""After a change of project or of its members: whoever no longer sees a task forgets it, and it leaves a sprint
	managed by one of them. Returns everyone concerned."""
	told: set[str] = set().union(*before.values())
	if not before:
		return told
	rows = frappe.db.sql(f"select * from `{TASKS}` where id in %s", (tuple(before),), as_dict=True)
	now = _audiences(rows)
	for row in rows:
		told |= now[row["id"]]
		for person in before[row["id"]] - now[row["id"]]:
			_leave(row["id"], person, "task", seq)
		if row["sprint"] and before[row["id"]] - now[row["id"]]:
			held = _held(row)
			if held and not _involved(held) <= now[row["id"]]:
				frappe.db.sql(f"update `{TASKS}` set sprint = null, seq = %s where id = %s", (seq, row["id"]))
	return told


def _task(task_id: str, user: str, lock: bool = True, deleted: bool = False) -> tuple[dict, list[str]]:
	"""A task the person may see, and whom it is given to; anyone else's answers like one that does not exist."""
	rows = frappe.db.sql(
		f"""select * from `{TASKS}` where id = %s {"" if deleted else "and deleted = 0"}
		{"for update" if lock else ""}""",
		task_id,
		as_dict=True,
	)
	others = _given([task_id])[task_id] if rows else []
	if not rows or user not in _audience(rows[0], others):
		raise ApiError(404, "not_found", "No such task")
	return rows[0], others


def _chosen(ids: list[str], owner: str, others: list[str], creating: bool = False) -> tuple[list[str], bool]:
	"""The accounts chosen for a task: other users, and whether its owner is one. Someone already on the task stays
	even when they can no longer use Flow; only newly chosen people must be eligible."""
	known = {view["id"]: name for name, view in _known([owner, *others]).items()}
	out, own = [], False
	for account in dict.fromkeys(ids):
		try:
			person = known.get(account) or _person(account)
		except ApiError:
			if not creating:
				raise
			continue  # written offline, and no longer possible: the task is kept
		if person == owner:
			own = True
		elif person not in out:
			out.append(person)
	return out, own


def _give(row: dict, before: list[str], after: list[str], actor: str) -> None:
	"""The task is now given to `after`. Whoever thereby stops seeing it is told by the caller."""
	for person in before:
		if person not in after:
			collab.remove_share(APP, row["id"], person)
	for person in after:
		if person not in before:
			collab.set_share(APP, row["id"], row["owner_user"], person, "editor", actor)
			frappe.db.sql(
				f"""insert into `{PERSONS}` (item, user, kind) values (%s, %s, 'task')
				on duplicate key update day_on = if(left_seq is null, day_on, null), left_seq = null, left_at = null""",
				(row["id"], person),
			)


def _leave(item: str, user: str, kind: str, seq: int) -> None:
	frappe.db.sql(
		f"""insert into `{PERSONS}` (item, user, kind, left_seq, left_at) values (%s, %s, %s, %s, %s)
		on duplicate key update day_on = null, left_seq = values(left_seq), left_at = values(left_at)""",
		(item, user, kind, seq, utcnow()),
	)


# --- statuses --------------------------------------------------------------------------------------------


def statuses() -> list[dict]:
	rows = frappe.db.sql(
		f"select id, name, color from `{STATUSES}` where deleted = 0 order by position, id", as_dict=True
	)
	return translation.attach(APP, "status", [dict(r) for r in rows])


def _administrator(user: str) -> None:
	if not planner(user):
		raise ApiError(403, "admin_required", "Only an administrator can change the statuses")


def _status(status: str) -> dict:
	rows = frappe.db.sql(
		f"select * from `{STATUSES}` where id = %s and deleted = 0 for update", status, as_dict=True
	)
	if not rows:
		raise ApiError(404, "not_found", "No such status")
	return rows[0]


def _statuses_changed(seq: int) -> dict:
	from cloudy_core.apps import app_role

	_announce(frappe.get_all("Has Role", {"role": app_role(APP), "parenttype": "User"}, pluck="parent"), seq)
	return {"statuses": statuses()}


def create_status(user: str, body: dict) -> dict:
	_administrator(user)
	seq = collab.next_seq(APP)
	if frappe.db.sql(f"select 1 from `{STATUSES}` where id = %s", body["id"]):
		return {"statuses": statuses()}  # a retried creation
	count, last = frappe.db.sql(f"select count(*), max(position) from `{STATUSES}` where deleted = 0")[0]
	if count >= MAX_STATUSES:
		raise ApiError(409, "too_many_statuses", f"At most {MAX_STATUSES} statuses")
	# Before "Completed" when that one comes last.
	done = frappe.db.sql(f"select position from `{STATUSES}` where id = %s", DONE)[0][0]
	position = last + 1
	if done == last:
		position = done
		frappe.db.sql(f"update `{STATUSES}` set position = position + 1 where id = %s", DONE)
	name = _line(body["name"], "name", 60)
	_insert(STATUSES, {"id": body["id"], "name": name, "color": body["color"], "position": position})
	translation.refresh(APP, "status", [body["id"]])
	return _statuses_changed(seq)


def update_status(user: str, status: str, body: dict) -> dict:
	"""Name and colour. One of the first statuses without a name is again named by the apps."""
	_administrator(user)
	seq = collab.next_seq(APP)
	_status(status)
	if "name" in body:
		name = _note(body["name"])
		if not name and status not in dict(DEFAULT_STATUSES):
			raise _invalid("name", "Some text is required")
		frappe.db.sql(
			f"update `{STATUSES}` set name = %s where id = %s", (name and _line(name, "name", 60), status)
		)
		translation.refresh(APP, "status", [status])
	if "color" in body:
		frappe.db.sql(f"update `{STATUSES}` set color = %s where id = %s", (body["color"], status))
	return _statuses_changed(seq)


def order_statuses(user: str, ids: list[str]) -> dict:
	"""The whole list in its new order; a status it does not name keeps its place after the others."""
	_administrator(user)
	seq = collab.next_seq(APP)
	known = [s["id"] for s in statuses()]
	wanted = [i for i in dict.fromkeys(ids) if i in known]
	for n, status in enumerate([*wanted, *(i for i in known if i not in wanted)]):
		frappe.db.sql(f"update `{STATUSES}` set position = %s where id = %s", (n, status))
	return _statuses_changed(seq)


def delete_status(user: str, status: str) -> dict:
	"""Its tasks go back to "To Do"; completed ones stay completed."""
	_administrator(user)
	if status in (TODO, DONE):
		raise ApiError(409, "status_required", "This status always exists")
	seq = collab.next_seq(APP)
	rows = frappe.db.sql(f"select deleted from `{STATUSES}` where id = %s for update", status)
	if rows and not rows[0][0]:
		frappe.db.sql(f"update `{STATUSES}` set deleted = 1 where id = %s", status)
		frappe.db.sql(f"update `{TASKS}` set status = null, seq = %s where status = %s", (seq, status))
	return _statuses_changed(seq)


def _new_status(body: dict, creating: bool = False) -> dict:
	"""The columns a request about `status` and `done` changes. "Completed" is `done`, whichever way it is said, and
	leaves the status underneath as it was."""
	out: dict = {}
	wanted = body.get("status")
	if "done" in body or wanted:
		out["done"] = body.get("done", wanted == DONE)
	if wanted and wanted != DONE:
		try:
			_status(wanted)
		except ApiError:
			if not creating:
				raise ApiError(409, "status_gone", "This status no longer exists") from None
			return out
		out["status"] = None if wanted == TODO else wanted
	return out


# --- views -----------------------------------------------------------------------------------------------


def _day(value: dt.date | None) -> str | None:
	return value.isoformat() if value else None


def _known(users) -> dict[str, dict]:
	"""user -> person. A disabled account keeps its id, without a name: the task is still theirs until its owner
	decides otherwise."""
	users = {u for u in users if u}
	out = collab.persons(list(users))
	if away := tuple(users - out.keys()):
		for account, user in frappe.db.sql(
			"select name, user from `tabCloudy Account` where user in %s", (away,)
		):
			out[user] = {"id": account, "name": "", "initials": "?"}
	return out


AWAY = {"id": "", "name": "", "initials": "?"}


def task_views(rows: list[dict], user: str) -> list[dict]:
	if not rows:
		return []
	ids = [r["id"] for r in rows]
	given = _given(ids)
	names = _known({u for others in given.values() for u in others} | {r["owner_user"] for r in rows})
	days: dict[str, dt.date] = {}
	if any(r["owner_user"] != user for r in rows):
		days = dict(
			frappe.db.sql(
				f"select item, day_on from `{PERSONS}` where user = %s and item in %s", (user, tuple(ids))
			)
		)
	sprints = {}
	if linked := {r["sprint"] for r in rows if r["sprint"]}:
		sprints = {
			s["id"]: s
			for s in frappe.db.sql(
				f"select id, owner_user, created_by, open_slot from `{SPRINTS}` where id in %s",
				(tuple(linked),),
				as_dict=True,
			)
		}
	out = []
	for r in rows:
		mine, sprint = r["owner_user"] == user, sprints.get(r["sprint"])
		chosen = [*([r["owner_user"]] if r["owner_does"] else []), *given[r["id"]]]
		seen = not sprint or user in (sprint["owner_user"], sprint["created_by"])
		# A deleted task keeps its fields here: a completed one still counts in the current sprint.
		out.append(
			{
				"id": r["id"],
				"title": r["title"],
				"note": r["note"],
				"project": r["project"],
				"sprint": r["sprint"] if seen else None,
				"in_other_sprint": bool(not seen and sprint["open_slot"]),
				"scheduled_on": _day(r["scheduled_on"]),
				"day_on": _day(r["day_on"] if mine else days.get(r["id"])),
				"priority": int(r["priority"]),
				"status": DONE if r["done_at"] else r["status"] or TODO,
				"open_status": r["status"] or TODO,
				"messages": int(r["messages"]),
				"activity": int(r["activity"]),
				"mine": mine,
				"owner": None if mine else names.get(r["owner_user"], AWAY),
				"assignees": [{**names.get(u, AWAY), "me": u == user} for u in chosen],
				"done_at": utc_iso(r["done_at"]),
				"created_at": utc_iso(r["created"]),
				"updated_at": utc_iso(r["updated"]),
				"seq": int(r["seq"]),
				"deleted": bool(r["deleted"]),
			}
		)
	return translation.attach(APP, "task", out)


def _task_view(task_id: str, user: str) -> dict:
	return task_views([_task(task_id, user, lock=False, deleted=True)[0]], user)[0]


def _forgotten_task(item: str, seq: int) -> dict:
	"""What the devices of someone who no longer sees a task receive: nothing of what it says."""
	at = utc_iso(utcnow())
	return {
		**dict.fromkeys(("note", "project", "sprint", "scheduled_on", "day_on", "owner", "done_at")),
		**{
			"id": item,
			"title": "",
			"priority": 0,
			"status": TODO,
			"open_status": TODO,
			"messages": 0,
			"activity": 0,
			"assignees": [],
			"in_other_sprint": False,
			"mine": False,
		},
		**{"created_at": at, "updated_at": at, "seq": seq, "deleted": True},
	}


def project_views(rows: list[dict], user: str) -> list[dict]:
	"""`access` is "full" for its owner and members, "limited" for someone who only sees some of its tasks: they learn
	its name, colour and owner, not who else is in it. `members` lists the owner first, and is empty when nobody was
	added."""
	members = _members([r["id"] for r in rows])
	names = _known({u for some in members.values() for u in some} | {r["owner_user"] for r in rows})
	administrator = any(user in some for some in members.values()) and planner(user)
	out = []
	for r in rows:
		mine, others = r["owner_user"] == user, members[r["id"]]
		full = mine or user in others
		shown = [r["owner_user"], *others] if full and others else []
		out.append(
			{
				"id": r["id"],
				"name": r["name"],
				"color": r["color"],
				"archived": bool(r["archived"]),
				"access": "full" if full else "limited",
				"mine": mine,
				"manage": mine or (full and administrator),
				"owner": None if mine else names.get(r["owner_user"], AWAY),
				"members": [{**names.get(u, AWAY), "me": u == user} for u in shown],
				"created_at": utc_iso(r["created"]),
				"seq": int(r["seq"]),
				"deleted": bool(r["deleted"]),
			}
		)
	return translation.attach(APP, "project", out)


def projects(user: str) -> list[dict]:
	"""Every project the person sees, whole or in part. Always the entire list: what is not in it is gone for them."""
	given = tuple(collab.shared_with(APP, user)) or ("",)
	member = tuple(collab.shared_with(MEMBERS, user)) or ("",)
	return project_views(
		frappe.db.sql(
			f"""select * from `{PROJECTS}` where deleted = 0 and (owner_user = %(user)s or id in %(member)s
				or id in (select project from `{TASKS}`
					where deleted = 0 and project is not null and (owner_user = %(user)s or id in %(given)s)))
			order by created""",
			{"user": user, "given": given, "member": member},
			as_dict=True,
		),
		user,
	)


def _project_view(project_id: str, user: str) -> dict:
	"""For whoever just changed it. An administrator who took themselves out no longer sees what it says."""
	row = _by_id(PROJECTS, project_id, lock=False)
	seen = next((p for p in projects(user) if p["id"] == project_id), None)
	return seen or {
		**project_views([row], user)[0],
		"name": "",
		"i18n": {},
		"owner": None,
		"members": [],
		"deleted": True,
	}


def sprint_views(rows: list[dict], user: str) -> list[dict]:
	names = _known(u for r in rows for u in (r["owner_user"], r["created_by"]) if u != user)
	may_plan = any(r["created_by"] == user for r in rows) and planner(user)
	out = [
		{
			"id": r["id"],
			"number": int(r["number"]),
			"name": r["name"],
			"starts_on": _day(r["starts_on"]),
			"ends_on": _day(r["ends_on"]),
			"time_zone": r["time_zone"],
			"ends_at": utc_iso(r["ends_at"]),
			"state": r["state"],
			# Whose work it is, and who prepared it, when that is somebody else.
			"person": None if r["owner_user"] == user else names.get(r["owner_user"], AWAY),
			"by": None if r["created_by"] in (None, user) else names.get(r["created_by"], AWAY),
			"manage": may_plan if r["created_by"] == user else not r["created_by"],
			"closed_at": utc_iso(r["closed_at"]),
			"closed_by": r["closed_by"],
			"total": None if r["total"] is None else int(r["total"]),
			"done": None if r["done"] is None else int(r["done"]),
			"seq": int(r["seq"]),
			"deleted": bool(r["deleted"]),
		}
		for r in rows
	]
	return translation.attach(APP, "sprint", out)


def _sprint_view(sprint_id: str, user: str) -> dict:
	return sprint_views([_sprint(sprint_id, user, manage=False, lock=False)], user)[0]


def _forgotten_sprint(item: str, seq: int) -> dict:
	at = utc_iso(utcnow())
	return {
		**dict.fromkeys(("name", "person", "by", "closed_at", "closed_by", "total", "done")),
		**{
			"id": item,
			"number": 0,
			"starts_on": at[:10],
			"ends_on": at[:10],
			"time_zone": "UTC",
			"ends_at": at,
		},
		**{"state": "ended", "manage": False, "seq": seq, "deleted": True},
	}


def changes(user: str, since: int | None = None) -> dict:
	"""Everything the apps show, or what changed after `since`."""
	if _close_if_due(user) + _release_orphans(user):
		frappe.db.commit()  # a GET is otherwise rolled back
	seq = collab.current_seq(APP)
	floor = int(frappe.db.get_default(FLOOR_KEY) or 0)
	full = since is None or since < floor or since > seq  # beyond the last number: a restored database
	given = tuple(collab.shared_with(APP, user)) or ("",)
	values = {
		"user": user,
		"given": given,
		"whole": _seen_through_projects(user),
		"since": since,
		"recent": utcnow() - dt.timedelta(days=RECENT_DAYS),
	}

	def rows(table: str, whose: str, order: str, wanted: str | None = None) -> list[dict]:
		where = wanted or ("deleted = 0" if full else "seq > %(since)s")
		return frappe.db.sql(
			f"select * from `{table}` where {whose} and ({where}) order by {order}", values, as_dict=True
		)

	# Tasks of archived projects are read in pages, when one is opened (`search_tasks`).
	wanted = f"""((deleted = 0 and (done_at is null or done_at > %(recent)s))
		or (done_at is not null and sprint in (select id from `{SPRINTS}`
			where open_slot is not null and (owner_user = %(user)s or created_by = %(user)s)))) and {ACTIVE}"""
	changed = None
	if not full:
		# A project brought back since then: its tasks did not change, and the device may not have them.
		values["back"] = tuple(
			frappe.db.sql(
				f"select id from `{PROJECTS}` where archive_seq > %s and archived = 0 and deleted = 0",
				since,
				pluck=True,
			)
		)
		if values["back"]:
			changed = f"seq > %(since)s or (project in %(back)s and {wanted})"
	order = "created" if full else "seq"
	tasks = [
		row
		for whose in (
			"owner_user = %(user)s",
			"id in %(given)s",
			"project in %(whole)s and owner_user != %(user)s and id not in %(given)s",
		)
		for row in rows(TASKS, whose, order, wanted if full else changed)
	]
	# Someone else's deleted task, seen through a project only: a new member never learns what it said. One that still
	# counts in a sprint of theirs keeps its words.
	counted = {
		s["id"]
		for s in rows(
			SPRINTS, "(owner_user = %(user)s or created_by = %(user)s)", "id", "open_slot is not null"
		)
	}
	theirs = set(given)
	hidden = [
		row
		for row in tasks
		if row["deleted"]
		and row["owner_user"] != user
		and row["id"] not in theirs
		and row["sprint"] not in counted
	]
	gone = {row["id"] for row in hidden}
	tasks = [row for row in tasks if row["id"] not in gone]
	sprints = sprint_views(rows(SPRINTS, "(owner_user = %(user)s or created_by = %(user)s)", "created"), user)
	tasks = task_views(tasks, user) + [_forgotten_task(row["id"], int(row["seq"])) for row in hidden]
	if not full:
		gone = frappe.db.sql(
			f"select item, kind, left_seq from `{PERSONS}` where user = %(user)s and left_seq > %(since)s",
			values,
			as_dict=True,
		)
		back = _back(user, [left["item"] for left in gone if left["kind"] == "task"])
		for left in gone:
			if left["item"] in back:
				continue
			if left["kind"] == "task":
				tasks.append(_forgotten_task(left["item"], int(left["left_seq"])))
			else:
				sprints.append(_forgotten_sprint(left["item"], int(left["left_seq"])))
	return {
		"tasks": tasks,
		"projects": projects(user),
		"sprints": sprints,
		"statuses": statuses(),
		"full": full,
		"seq": seq,
	}


def _back(user: str, items: list[str]) -> set[str]:
	"""Tasks the person had lost and sees again, through their project."""
	if not items:
		return set()
	rows = frappe.db.sql(f"select * from `{TASKS}` where id in %s", (tuple(items),), as_dict=True)
	return {item for item, users in _audiences(rows).items() if user in users}


def summary(user: str, day: str) -> dict:
	"""Home's line: My Day on `day` (the device's), without loading the tasks. A date only brings in what the person
	wrote or was given; another task of a shared project is there when they put it in themselves."""
	rows = frappe.db.sql(
		f"""select
			sum(done_at is null and (scheduled_on = %(day)s or my_day = %(day)s)) as open,
			sum(done_at is not null) as done,
			sum(done_at is null and coalesce(my_day, '1000-01-01') != %(day)s
				and (scheduled_on < %(day)s or (scheduled_on is null and my_day < %(day)s))) as earlier
		from (
			select done_at, scheduled_on, day_on as my_day from `{TASKS}`
			where owner_user = %(user)s and deleted = 0 and (done_at is null or done_at > %(recent)s) and {ACTIVE}
			union all
			select t.done_at, t.scheduled_on, p.day_on from `{TASKS}` t
			left join `{PERSONS}` p on p.item = t.id and p.user = %(user)s
			where t.id in %(given)s and t.deleted = 0 and (t.done_at is null or t.done_at > %(recent)s) and {ACTIVE}
			union all
			select t.done_at, null, p.day_on from `{PERSONS}` p join `{TASKS}` t on t.id = p.item
			where p.user = %(user)s and p.day_on is not null and t.project in %(whole)s and t.owner_user != %(user)s
				and t.id not in %(given)s and t.deleted = 0 and (t.done_at is null or t.done_at > %(recent)s) and {ACTIVE}
		) mine
		where done_at is null or scheduled_on = %(day)s or my_day = %(day)s""",
		{
			"user": user,
			"day": _date(day, "day"),
			"recent": utcnow() - dt.timedelta(days=RECENT_DAYS),
			"given": tuple(collab.shared_with(APP, user)) or ("",),
			"whole": _seen_through_projects(user),
		},
		as_dict=True,
	)[0]
	return {key: int(rows[key] or 0) for key in ("open", "done", "earlier")}


# --- tasks -----------------------------------------------------------------------------------------------


def _task_fields(user: str, body: dict, creating: bool = False) -> dict:
	out: dict = {}
	if "title" in body:
		out["title"] = _line(body["title"], "title", 300)
	if "note" in body:
		out["note"] = _note(body["note"])
	for field in ("scheduled_on", "day_on"):
		if field in body:
			out[field] = _date(body[field], field)
	if "priority" in body:
		out["priority"] = body["priority"]
	if "project" in body:
		out["project"] = body["project"]
		try:
			if body["project"]:
				_project(body["project"], user)
		except ApiError:
			if not creating:
				raise
			out["project"] = None  # written offline, and the project is gone by now: the task is kept
	return out


def _target(sprint_id: str, user: str, doers: set[str]) -> dict:
	"""An open sprint this person manages, for one of those who do the task. Locked before any task."""
	row = _sprint(sprint_id, user)
	if not row["open_slot"]:
		raise ApiError(409, "sprint_ended", "This sprint has ended")
	if row["owner_user"] not in doers:
		raise ApiError(409, "sprint_of_another", "A sprint only holds tasks of the person it is for")
	return row


def _resting(project_id: str | None) -> bool:
	"""Is this project archived? Its tasks enter no sprint. Read with a lock: it cannot be archived until this request
	is done, and one archived a moment ago is seen."""
	return bool(
		project_id
		and frappe.db.sql(
			f"select id from `{PROJECTS}` where id = %s and archived = 1 and deleted = 0 lock in share mode",
			project_id,
		)
	)


def _held(row: dict) -> dict | None:
	"""The open sprint a task is in now."""
	sprint = _by_id(SPRINTS, row["sprint"], lock=False) if row["sprint"] else None
	return sprint if sprint and sprint["open_slot"] and not sprint["deleted"] else None


def create_task(user: str, body: dict) -> dict:
	_close_if_due(user)
	seq = collab.next_seq(APP)
	existing = _new_id(TASKS, body["id"], user)
	if existing:
		return _task_view(body["id"], user)  # a retried creation; restoring a deleted task is explicit
	# Those of archived projects count too: the limit is on what is stored.
	open_tasks = frappe.db.sql(
		f"select count(*) from `{TASKS}` where owner_user = %s and deleted = 0 and done_at is null", user
	)[0][0]
	if open_tasks >= MAX_TASKS:
		raise ApiError(409, "too_many_tasks", f"At most {MAX_TASKS} open tasks")
	# Written offline: a person or a sprint that is no longer possible is left out, and the task is kept.
	others, own = _chosen(body.get("assignees") or [], user, [], creating=True)
	doers = _doers({"owner_user": user, "owner_does": own}, others)
	sprint = None
	if body.get("sprint") and not _resting(body.get("project")):
		try:
			sprint = _target(body["sprint"], user, doers)["id"]
		except ApiError:
			sprint = None
	now = utcnow()
	status = _new_status(body, creating=True)
	row = {
		"id": body["id"],
		"owner_user": user,
		**_task_fields(user, body, creating=True),
		"sprint": sprint,
		"owner_does": int(own),
		"status": status.get("status"),
		"done_at": now if status.get("done") else None,
		"created": now,
		"updated": now,
		"seq": seq,
	}
	_insert(TASKS, row)
	_give(row, [], others, user)
	translation.refresh(APP, "task", [body["id"]])
	_announce(_audience({"project": None, **row}, others), seq)
	return _task_view(body["id"], user)


def _done_at(body: dict, created: dt.datetime) -> dt.datetime:
	"""When it was completed, as the device says (without a connection, or undoing a reopening): never in the future, nor
	before the task existed."""
	now = utcnow()
	try:
		said = dt.datetime.fromisoformat(body["done_at"])
		return min(now, max(created, said.astimezone(dt.UTC).replace(tzinfo=None)))
	except KeyError, TypeError, ValueError, OverflowError:
		return now


def update_task(user: str, task_id: str, body: dict) -> dict:
	_close_if_due(user)
	row, others = _task(task_id, user, lock=False)
	if row["sprint"]:
		_close_one(row["sprint"])  # possibly a sprint this person does not see
	mine = row["owner_user"] == user
	body = {k: v for k, v in body.items() if k != "project" or v != row["project"]}
	if not mine:
		_as_member(row, others, body, user)
	after, own = others, row["owner_does"]
	if "assignees" in body:
		after, own = _chosen(body["assignees"], row["owner_user"], others)
	doers = _doers({**row, "owner_does": own}, after)
	target = _target(body["sprint"], user, doers) if body.get("sprint") else None
	before = (row["owner_does"], row["project"], others)
	row, others = _task(task_id, user)
	if (row["owner_does"], row["project"], others) != before:
		raise frappe.QueryDeadlockError  # given to others or moved meanwhile: the router runs the request again
	values = _task_fields(user, body)
	status = _new_status(body)
	finished = status.get("done", bool(row["done_at"]))
	if finished != bool(row["done_at"]):
		values["done_at"] = _done_at(body, row["created"]) if finished else None
	if "status" in status:
		values["status"] = status["status"]
	held = _held(row)
	seen_by = _audience(row, others)
	will_see = _audience({**row, "project": values.get("project", row["project"])}, after)
	if "sprint" in body and body["sprint"] != row["sprint"]:
		if held and not _manages(held, user):
			raise ApiError(409, "task_in_sprint", "This task is in a sprint managed by someone else")
		if target and _resting(values.get("project", row["project"])):
			raise ApiError(409, "project_archived", "The project of this task is archived")
		values["sprint"] = target["id"] if target else None
	elif held and not (held["owner_user"] in doers and _involved(held) <= will_see):
		values["sprint"] = (
			None  # the work of someone who no longer does it, or managed by someone who no longer sees it
		)
	if (
		held
		and values.get("sprint", held["id"]) == held["id"]
		and values.get("project")
		and _resting(values["project"])
	):
		raise ApiError(409, "project_archived", "The project is archived, and the task is in an open sprint")
	values["owner_does"] = int(own)
	own_day = values.pop("day_on", None) if not mine else None
	day_changed = not mine and "day_on" in body and own_day != _day_of(task_id, user)
	values = {k: v for k, v in values.items() if v != row[k]}
	given = set(after) != set(others)
	if values or given or day_changed:
		seq = collab.next_seq(APP)
		_update(TASKS, task_id, values, seq)
		if given:
			_give(row, others, after, user)
		for person in seen_by - will_see:
			_leave(task_id, person, "task", seq)
		_record(row, others, values, after, user, seq)
		translation.refresh(APP, "task", [task_id])
		if day_changed:
			frappe.db.sql(
				f"""insert into `{PERSONS}` (item, user, kind, day_on) values (%s, %s, 'task', %s)
				on duplicate key update day_on = values(day_on), left_seq = null, left_at = null""",
				(task_id, user, own_day),
			)
		_announce(seen_by | will_see, seq)
	if user not in will_see:  # the project's owner took someone else's task out of it
		return _forgotten_task(task_id, seq)
	return _task_view(task_id, user)


def _as_member(row: dict, others: list[str], body: dict, user: str) -> None:
	"""What someone who did not write the task may decide about it. Members of its project choose who does it, among
	themselves: only the person who wrote it can show it to anybody else. The project's owner can take it out."""
	if "project" in body and (body["project"] or not _owns_project(row["project"], user)):
		raise ApiError(403, "read_only", "Only the person who wrote the task can move it")
	if "assignees" not in body:
		return
	if row["project"] not in _seen_through_projects(user):
		raise ApiError(403, "read_only", "Only the person who wrote the task can change that")
	after, _ = _chosen(body["assignees"], row["owner_user"], others)
	if not {*after} <= _audience(row, others):
		raise ApiError(
			409, "not_in_project", "This person is not in the project of the task", field="assignees"
		)


def _record(row: dict, others: list[str], values: dict, after: list[str], user: str, seq: int) -> None:
	"""What the task's people read in its activity: its status, and who does it."""
	from cloudy_flow import activity

	entries: list[tuple[str, dict]] = []
	now = values.get("status", row["status"]) or TODO
	if "done_at" in values or ("status" in values and not row["done_at"]):
		kind = "status" if "done_at" not in values else "done" if values["done_at"] else "reopened"
		name = frappe.db.sql(f"select name from `{STATUSES}` where id = %s", now)
		entries.append((kind, {} if kind == "done" else {"status": now, "name": name and name[0][0]}))
	was = [*([row["owner_user"]] if row["owner_does"] else []), *others]
	owner_now = values.get("owner_does", row["owner_does"])
	is_now = [*([row["owner_user"]] if owner_now else []), *after]
	for kind, people in (
		("assigned", [p for p in is_now if p not in was]),
		("unassigned", [p for p in was if p not in is_now]),
	):
		if people:
			entries.append((kind, {"people": people}))
	for kind, detail in entries:
		activity.log(row["id"], user, kind, seq, **detail)
	if entries:
		frappe.db.sql(f"update `{TASKS}` set activity = %s where id = %s", (seq, row["id"]))


def _day_of(task_id: str, user: str) -> dt.date | None:
	rows = frappe.db.sql(f"select day_on from `{PERSONS}` where item = %s and user = %s", (task_id, user))
	return rows[0][0] if rows else None


def set_deleted(user: str, task_id: str, deleted: bool) -> dict:
	"""Delete a task, or bring it back as it was. Both can be repeated."""
	_close_if_due(user)
	row, others = _task(task_id, user, lock=False, deleted=True)
	if row["owner_user"] != user:
		raise ApiError(403, "read_only", "Only the person who wrote the task can delete it")
	if row["sprint"]:
		_close_one(row["sprint"])
	row, others = _task(task_id, user, deleted=True)
	if bool(row["deleted"]) != deleted:
		values: dict = {"deleted": int(deleted)}
		if not deleted and row["sprint"]:
			sprint = _by_id(SPRINTS, row["sprint"], lock=False)
			if not sprint or sprint["deleted"] or (sprint["open_slot"] and _resting(row["project"])):
				values["sprint"] = None
		seq = collab.next_seq(APP)
		_update(TASKS, task_id, values, seq)
		_announce(_audience(row, others), seq)
	return _task_view(task_id, user)


def search_tasks(user: str, body: dict) -> dict:
	"""Completed, recently deleted or unfinished tasks, the latest first, in pages. Those of an archived project only
	when it is asked for; what was deleted is always listed, as only here it can be restored."""
	deleted = body["state"] == "deleted"
	order = {"deleted": "updated", "open": "created"}.get(body["state"], "done_at")
	# What was deleted can only be restored by its owner.
	where = [
		"(owner_user = %s)" if deleted else "(owner_user = %s or id in %s or project in %s)",
		f"deleted = {int(deleted)}",
		f"{order} is not null",
	]
	values: list = [user]
	if not deleted:
		values += [tuple(collab.shared_with(APP, user)) or ("",), _seen_through_projects(user)]
	if body["state"] == "open":
		where.append("done_at is null")
	if body.get("project"):
		where.append("project = %s")
		values.append(body["project"])
	elif not deleted:
		where.append(ACTIVE)
	text = re.sub(r"\s+", " ", body.get("text") or "").strip()
	if text:
		like = "%" + re.sub(r"([\\%_])", r"\\\1", text) + "%"
		found, words = translation.matching(APP, "task", like)
		where.append(f"(title like %s or note like %s or {found})")
		values += [like, like, *words]
	if body.get("after"):
		stamp, _, last = body["after"].partition("~")
		try:
			at = dt.datetime.fromisoformat(stamp)
		except ValueError:
			raise _invalid("after", "Not a page") from None
		if at.tzinfo or not last:
			raise _invalid("after", "Not a page")
		where.append(f"({order} < %s or ({order} = %s and id < %s))")
		values += [at, at, last]
	limit = body.get("limit", 50)
	rows = frappe.db.sql(
		f"select * from `{TASKS}` where {' and '.join(where)} order by {order} desc, id desc limit %s",
		(*values, limit + 1),
		as_dict=True,
	)
	more = len(rows) > limit
	rows = rows[:limit]
	return {
		"tasks": task_views(rows, user),
		"next": f"{rows[-1][order].isoformat()}~{rows[-1]['id']}" if more else None,
	}


# --- projects --------------------------------------------------------------------------------------------


def _project(project_id: str, user: str, manage: bool = False) -> tuple[dict, list[str]]:
	"""A project the person sees whole, and its members. Its owner manages it, and so does an administrator who is a
	member; an administrator who is not one does not learn that it exists."""
	row = _by_id(PROJECTS, project_id)
	members = _members([project_id])[project_id] if row else []
	if not row or row["deleted"] or user not in (row["owner_user"], *members):
		if any(p["id"] == project_id for p in projects(user)):
			raise ApiError(403, "read_only", "You only see some of the tasks of this project")
		raise ApiError(404, "not_found", "No such project")
	if manage and row["owner_user"] != user and not planner(user):
		raise ApiError(
			403, "read_only", "Only the owner or an administrator among its members can change that"
		)
	return row, members


def _owns_project(project_id: str | None, user: str) -> bool:
	row = _by_id(PROJECTS, project_id, lock=False) if project_id else None
	return bool(row and not row["deleted"] and row["owner_user"] == user)


def _project_tasks(project_id: str, lock: bool = True) -> dict[str, set[str]]:
	"""Its tasks with everyone who sees each."""
	return _audiences(
		frappe.db.sql(
			f"""select id, owner_user, project from `{TASKS}` where project = %s order by id
			{"for update" if lock else ""}""",
			project_id,
			as_dict=True,
		)
	)


def _open_sprints(project_id: str, lock: bool = False) -> list[dict]:
	"""The sprints being prepared or running that hold tasks of this project, with how many."""
	rows = frappe.db.sql(
		f"""select s.*, t.id task from `{TASKS}` t join `{SPRINTS}` s on s.id = t.sprint
		where t.project = %s and t.deleted = 0 and s.open_slot is not null and s.deleted = 0
		order by s.open_slot, s.ends_on, s.id {"for update" if lock else ""}""",
		project_id,
		as_dict=True,
	)
	found: dict[str, dict] = {}
	for r in rows:
		found.setdefault(r["id"], {**r, "tasks": 0})["tasks"] += 1
	return list(found.values())


def _close_due_in(project_id: str) -> None:
	"""Those whose last day has passed have ended: they hold nothing back."""
	for s in _open_sprints(project_id):
		_close_one(s["id"])


def project_sprints(user: str, project_id: str) -> dict:
	"""What keeps the project from being archived. Of somebody else's sprint only the person and the number of tasks are
	told, as everywhere: its name and dates are theirs."""
	_close_due_in(project_id)
	_project(project_id, user, manage=True)
	rows = _open_sprints(project_id)
	names = _known({r["owner_user"] for r in rows})
	return {
		"sprints": [
			{
				"sprint": sprint_views([r], user)[0] if user in _involved(r) else None,
				"person": None if r["owner_user"] == user else names.get(r["owner_user"], AWAY),
				"state": r["state"],
				"tasks": r["tasks"],
			}
			for r in rows
		]
	}


def create_project(user: str, body: dict) -> dict:
	seq = collab.next_seq(APP)
	existing = _new_id(PROJECTS, body["id"], user)
	if existing:
		return project_views([existing], user)[0]
	count, colors = 0, dict.fromkeys(COLORS, 0)
	for r in frappe.db.sql(
		f"select color from `{PROJECTS}` where owner_user = %s and deleted = 0", user, as_dict=True
	):
		count += 1
		colors[r["color"]] += 1
	if count >= MAX_PROJECTS:
		raise ApiError(409, "too_many_projects", f"At most {MAX_PROJECTS} projects")
	# Written offline: a person who can no longer be added is left out, and the project is kept.
	members, _ = _chosen(body.get("members") or [], user, [], creating=True)
	now = utcnow()
	_insert(
		PROJECTS,
		{
			"id": body["id"],
			"owner_user": user,
			"name": _line(body["name"], "name", 140),
			"color": body.get("color") or min(COLORS, key=lambda c: colors[c]),
			"created": now,
			"updated": now,
			"seq": seq,
		},
	)
	for person in members:
		collab.set_share(MEMBERS, body["id"], user, person, "editor", user)
	translation.refresh(APP, "project", [body["id"]])
	_announce({user, *members}, seq)
	return _project_view(body["id"], user)


def update_project(user: str, project_id: str, body: dict) -> dict:
	"""Name, colour, archive and members. Someone taken out keeps the tasks they own or were given, and sees the
	project through these only. Archiving writes nothing on its tasks (ACTIVE), and is refused while an open sprint
	holds any of them."""
	if body.get("archived"):
		_close_due_in(project_id)
	row, members = _project(project_id, user, manage=True)
	values = {k: body[k] for k in ("color", "archived") if k in body}
	if "name" in body:
		values["name"] = _line(body["name"], "name", 140)
	values = {k: v for k, v in values.items() if v != row[k]}
	after = members
	if "members" in body:
		after, _ = _chosen(body["members"], row["owner_user"], members)
	if not values and set(after) == set(members):
		return _project_view(project_id, user)
	if values.get("archived") and _open_sprints(project_id, lock=True):
		raise ApiError(409, "project_in_sprint", "Tasks of this project are in an open sprint")
	seq = collab.next_seq(APP)
	before = _project_tasks(project_id, lock=set(after) != set(members))
	if "archived" in values:
		values["archive_seq"] = seq
	told = {row["owner_user"], *members, *after}.union(*before.values())
	if set(after) != set(members):
		for person in members:
			if person not in after:
				collab.remove_share(MEMBERS, project_id, person)
		for person in after:
			if person not in members:
				collab.set_share(MEMBERS, project_id, row["owner_user"], person, "editor", user)
		# New members receive its tasks, however old; those of an archived project when they open it.
		if not values.get("archived", row["archived"]):
			frappe.db.sql(
				f"update `{TASKS}` set seq = %s where project = %s and deleted = 0", (seq, project_id)
			)
		_settle(before, seq)
	_update(PROJECTS, project_id, values, seq)
	translation.refresh(APP, "project", [project_id])
	_announce(told, seq)
	return _project_view(project_id, user)


def delete_project(user: str, project_id: str) -> None:
	"""Its tasks stay with their owners and the people they are given to, without a project."""
	row = _by_id(PROJECTS, project_id)
	if row and row["deleted"] and row["owner_user"] == user:
		return
	row, members = _project(project_id, user)
	if row["owner_user"] != user:
		raise ApiError(403, "read_only", "Only the owner of a project can delete it")
	seq = collab.next_seq(APP)
	_announce(_unlink(row, members, seq), seq)


def _unlink(row: dict, members: list[str], seq: int) -> set[str]:
	"""Ends a project. Returns everyone concerned."""
	before = _project_tasks(row["id"])
	_update(PROJECTS, row["id"], {"deleted": 1}, seq)
	frappe.db.sql(f"update `{TASKS}` set project = null, seq = %s where project = %s", (seq, row["id"]))
	collab.remove_item(MEMBERS, row["id"])
	return _settle(before, seq) | {row["owner_user"], *members}


# --- sprints ---------------------------------------------------------------------------------------------


def _period(body: dict, row: dict | None = None) -> dict:
	"""The dates and time zone sent, completed by those of the sprint."""
	zone = body.get("time_zone") or (row and row["time_zone"])
	try:
		valid_zone(zone)
	except ValueError:
		raise _invalid("time_zone", "Unknown time zone") from None
	starts = _date(body.get("starts_on"), "starts_on") or (row and row["starts_on"])
	ends = _date(body.get("ends_on"), "ends_on") or (row and row["ends_on"])
	if not 0 <= (ends - starts).days < MAX_SPRINT_DAYS:
		raise _invalid("ends_on", f"A sprint lasts 1 to {MAX_SPRINT_DAYS} days")
	midnight = dt.datetime.combine(ends + dt.timedelta(days=1), dt.time())
	return {"starts_on": starts, "ends_on": ends, "time_zone": zone, "ends_at": wall_to_utc(midnight, zone)}


def _manages(row: dict, user: str) -> bool:
	"""The administrator who prepared it, or the person themselves when nobody did it for them."""
	if row["created_by"]:
		return row["created_by"] == user and planner(user)
	return row["owner_user"] == user


def _sprint(sprint_id: str, user: str, manage: bool = True, lock: bool = True, deleted: bool = False) -> dict:
	"""A sprint the person may see, or manage; any other answers like one that does not exist."""
	row = _by_id(SPRINTS, sprint_id, lock)
	if not row or (row["deleted"] and not deleted) or user not in (row["owner_user"], row["created_by"]):
		raise ApiError(404, "not_found", "No such sprint")
	if manage and not _manages(row, user):
		raise ApiError(403, "read_only", "This sprint is managed by the person who prepared it")
	return row


def _involved(row: dict) -> set[str]:
	return {row["owner_user"], row["created_by"] or row["owner_user"]}


def _touch_hidden(row: dict, seq: int) -> set[str]:
	"""Tasks also seen by people who do not see this sprint: they are free again, and those devices must learn it."""
	involved = _involved(row)
	tasks = frappe.db.sql(
		f"select id, owner_user, project from `{TASKS}` where sprint = %s", row["id"], as_dict=True
	)
	viewers = {i: users - involved for i, users in _audiences(tasks).items()}
	if hidden := tuple(i for i, users in viewers.items() if users):
		frappe.db.sql(f"update `{TASKS}` set seq = %s where id in %s", (seq, hidden))
	return set().union(*viewers.values())


def create_sprint(user: str, body: dict) -> dict:
	"""A sprint being prepared, for oneself or, by an administrator, for someone who can use Flow."""
	_close_if_due(user)
	seq = collab.next_seq(APP)
	existing = _new_id(SPRINTS, body["id"], user)
	if existing:
		return _sprint_view(body["id"], user)
	owner = _person(body["person"]) if body.get("person") else user
	by = None if owner == user else user
	if by and not planner(user):
		raise ApiError(403, "admin_required", "Only an administrator can prepare a sprint for someone else")
	open_now = frappe.db.sql(
		f"select count(*) from `{SPRINTS}` where open_slot is not null and coalesce(created_by, owner_user) = %s",
		user,
	)[0][0]
	if open_now >= MAX_SPRINTS:
		raise ApiError(409, "too_many_sprints", f"At most {MAX_SPRINTS} open sprints")
	# Numbered apart for each pair: a number never tells how many sprints somebody has of their own.
	last = frappe.db.sql(
		f"""select max(number) from `{SPRINTS}` where owner_user = %s and created_by <=> %s and deleted = 0
		for update""",
		(owner, by),
	)[0][0]
	now = utcnow()
	row = {
		"id": body["id"],
		"owner_user": owner,
		"created_by": by,
		"number": int(last or 0) + 1,
		"name": _note(body.get("name")),
		**_period(body),
		"state": "draft",
		"open_slot": "draft",
		"created": now,
		"updated": now,
		"seq": seq,
	}
	_insert(SPRINTS, row)
	translation.refresh(APP, "sprint", [body["id"]])
	_announce(_involved(row), seq)
	return _sprint_view(body["id"], user)


def update_sprint(user: str, sprint_id: str, body: dict) -> dict:
	"""Name and dates. A running sprint keeps its first day, and its last day cannot move into the past."""
	_close_if_due(user)
	row = _sprint(sprint_id, user)
	values: dict = {}
	if "name" in body:
		values["name"] = _note(body["name"])
	if body.keys() & {"starts_on", "ends_on", "time_zone"}:
		if row["state"] == "ended":
			raise ApiError(409, "sprint_ended", "This sprint has ended")
		if row["state"] == "active" and body.get("starts_on", _day(row["starts_on"])) != _day(
			row["starts_on"]
		):
			raise ApiError(409, "sprint_started", "This sprint has started")
		values |= _period(body, row)
		if row["state"] == "active" and values["ends_at"] <= utcnow():
			raise _invalid("ends_on", "The last day is in the past")
	values = {k: v for k, v in values.items() if v != row[k]}
	if values:
		seq = collab.next_seq(APP)
		_update(SPRINTS, sprint_id, values, seq)
		translation.refresh(APP, "sprint", [sprint_id])
		_announce(_involved(row), seq)
	return _sprint_view(sprint_id, user)


def delete_sprint(user: str, sprint_id: str) -> None:
	"""Only one being prepared; its tasks stay."""
	row = _sprint(sprint_id, user, deleted=True)
	if row["deleted"]:
		return
	if row["state"] != "draft":
		raise ApiError(409, "sprint_started", "This sprint has started")
	seq = collab.next_seq(APP)
	_update(SPRINTS, sprint_id, {"deleted": 1, "open_slot": None}, seq)
	others = _touch_hidden(row, seq)
	frappe.db.sql(f"update `{TASKS}` set sprint = null, seq = %s where sprint = %s", (seq, sprint_id))
	_announce(_involved(row) | others, seq)


def set_sprint_tasks(user: str, sprint_id: str, add: list[str], remove: list[str]) -> dict:
	"""Puts tasks in an open sprint and takes others out. The whole request is refused when a task is not the
	person's to see, is not done by the person the sprint is for, or is already in another open sprint."""
	_close_if_due(user)
	row = _sprint(sprint_id, user)
	if not row["open_slot"]:
		raise ApiError(409, "sprint_ended", "This sprint has ended")
	ids = set(add) | set(remove)
	if ids:
		found = frappe.db.sql(
			f"select * from `{TASKS}` where deleted = 0 and id in %s order by id for update",
			(tuple(ids),),
			as_dict=True,
		)
		given = _given(ids)
		seen_by = _audiences(found, given)
		resting = {p for p in {t["project"] for t in found} if _resting(p)}
		if len([t for t in found if user in seen_by[t["id"]]]) != len(ids):
			raise ApiError(404, "not_found", "No such task")
		for task in found:
			if task["id"] not in add:
				continue
			if row["owner_user"] not in _doers(task, given[task["id"]]):
				raise ApiError(409, "sprint_of_another", "A sprint only holds tasks of the person it is for")
			if task["sprint"] != sprint_id and _held(task):
				raise ApiError(409, "task_in_sprint", "A task is already in another sprint")
			if task["sprint"] != sprint_id and task["project"] in resting:
				raise ApiError(409, "project_archived", "The project of a task is archived")
		seq, now = collab.next_seq(APP), utcnow()
		if remove:
			frappe.db.sql(
				f"update `{TASKS}` set sprint = null, seq = %s, updated = %s where id in %s and sprint = %s",
				(seq, now, tuple(remove), sprint_id),
			)
		if add:
			frappe.db.sql(
				f"""update `{TASKS}` set sprint = %s, seq = %s, updated = %s
				where id in %s and not (sprint <=> %s)""",
				(sprint_id, seq, now, tuple(add), sprint_id),
			)
		_announce(_involved(row).union(*seen_by.values()), seq)
	return changes(user, None if not ids else seq - 1)


def start_sprint(user: str, sprint_id: str, body: dict) -> dict:
	"""Starts today, whatever day was planned; others may be running. Starting it again changes nothing."""
	_close_if_due(user)
	row = _sprint(sprint_id, user)
	if row["state"] == "ended":
		raise ApiError(409, "sprint_ended", "This sprint has ended")
	if row["state"] == "active":
		return _sprint_view(sprint_id, user)
	zone = body.get("time_zone") or row["time_zone"]
	try:
		today = utc_to_wall(utcnow(), zone).date()
	except ValueError:
		raise _invalid("time_zone", "Unknown time zone") from None
	values = _period({**body, "time_zone": zone, "starts_on": today.isoformat()}, row)
	seq = collab.next_seq(APP)
	_update(SPRINTS, sprint_id, {**values, "state": "active", "open_slot": "active"}, seq)
	_announce(_involved(row), seq)
	return _sprint_view(sprint_id, user)


def end_sprint(user: str, sprint_id: str) -> dict:
	"""Ends a running sprint now. Ending it again gives the same result."""
	_close_if_due(user)
	row = _sprint(sprint_id, user)
	if row["state"] == "draft":
		raise ApiError(409, "sprint_not_started", "This sprint has not started")
	if row["state"] == "active":
		_close(row, "manual", utcnow())
	return sprint_result(user, sprint_id)


def _close(row: dict, by: str, at: dt.datetime) -> None:
	"""Copies what was in the sprint. A completed task that was deleted since still counts; an open one does not.
	Only tasks the person who manages the sprint still sees are named."""
	manager = row["created_by"] or row["owner_user"]
	frappe.db.sql(
		f"""insert into `{RESULTS}` (sprint, task, title, project_name, project_color, done, done_at)
		select t.sprint, t.id, t.title, p.name, p.color, t.done_at is not null, t.done_at
		from `{TASKS}` t left join `{PROJECTS}` p
			on p.id = t.project and p.deleted = 0
		where t.sprint = %s and (t.deleted = 0 or t.done_at is not null)
			and (t.owner_user = %s or p.owner_user = %s or exists(select 1 from `{collab.SHARE}` s
				where s.user = %s and ((s.app = %s and s.item = t.id) or (s.app = %s and s.item = p.id))))""",
		(row["id"], manager, manager, manager, APP, MEMBERS),
	)
	total, done = frappe.db.sql(
		f"select count(*), coalesce(sum(done), 0) from `{RESULTS}` where sprint = %s", row["id"]
	)[0]
	seq = collab.next_seq(APP)
	_update(
		SPRINTS,
		row["id"],
		{
			"state": "ended",
			"open_slot": None,
			"closed_at": at,
			"closed_by": by,
			"total": int(total),
			"done": int(done),
		},
		seq,
	)
	_announce(_involved(row) | _touch_hidden(row, seq), seq)


def _close_if_due(user: str) -> int:
	"""Every sprint this person does or manages whose last day has passed."""
	due = frappe.db.sql(
		f"""select id from `{SPRINTS}` where open_slot = 'active' and ends_at <= %s
		and (owner_user = %s or created_by = %s) order by id""",
		(utcnow(), user, user),
		pluck=True,
	)
	return sum(_close_one(sprint_id) for sprint_id in due)


def _close_one(sprint_id: str) -> bool:
	row = _by_id(SPRINTS, sprint_id, lock=False)
	if not row or row["open_slot"] != "active" or row["ends_at"] > utcnow():
		return False
	row = _by_id(SPRINTS, sprint_id)
	if row["open_slot"] != "active" or row["ends_at"] > utcnow():
		return False
	_close(row, "auto", row["ends_at"])
	return True


def _release_orphans(user: str) -> int:
	"""A sprint whose administrator is one no longer (or lost Flow) passes to the person who does it."""
	from cloudy_core.api.router import is_admin
	from cloudy_core.apps import access_for

	creators = frappe.db.sql(
		f"""select distinct created_by from `{SPRINTS}`
		where created_by is not null and (owner_user = %s or created_by = %s)""",
		(user, user),
		pluck=True,
	)
	return sum(
		_release(by)
		for by in creators
		if not (frappe.db.get_value("User", by, "enabled") and is_admin(by) and access_for(by).get(APP))
	)


def _release(creator: str) -> int:
	rows = frappe.db.sql(
		f"select * from `{SPRINTS}` where created_by = %s order by id for update", creator, as_dict=True
	)
	for row in rows:
		seq = collab.next_seq(APP)
		_update(SPRINTS, row["id"], {"created_by": None}, seq)
		frappe.db.sql(f"update `{TASKS}` set seq = %s where sprint = %s", (seq, row["id"]))
		_leave(row["id"], creator, "sprint", seq)
		_announce(_involved(row), seq)
	return len(rows)


def sprint_result(user: str, sprint_id: str) -> dict:
	row = _sprint(sprint_id, user, manage=False, lock=False)
	if row["state"] != "ended":
		raise ApiError(409, "sprint_not_ended", "This sprint has not ended")
	copies = frappe.db.sql(
		f"select * from `{RESULTS}` where sprint = %s order by done desc, done_at, title",
		sprint_id,
		as_dict=True,
	)
	# Unfinished today, still this person's work, and in no other open sprint: can go into another one.
	free = set()
	if ids := [r["task"] for r in copies if not r["done"]]:
		given = _given(ids)
		for t in frappe.db.sql(
			f"select id, owner_user, owner_does, sprint from `{TASKS}` where id in %s and deleted = 0 and done_at is null and {ACTIVE}",
			(tuple(ids),),
			as_dict=True,
		):
			if row["owner_user"] in _doers(t, given[t["id"]]) and not _held(t):
				free.add(t["id"])
	titles = translation.of_texts(user, APP, "task", "title", [r["title"] for r in copies])
	names = translation.of_texts(user, APP, "project", "name", [r["project_name"] or "" for r in copies])
	return {
		"sprint": sprint_views([row], user)[0],
		"tasks": [
			{
				"id": r["task"],
				"title": r["title"],
				"project_name": r["project_name"],
				"project_color": r["project_color"],
				"done": bool(r["done"]),
				"done_at": utc_iso(r["done_at"]),
				"open": r["task"] in free,
				"i18n": {k: v for k, v in (("title", title), ("project_name", name)) if v},
			}
			for r, title, name in zip(copies, titles, names, strict=True)
		],
	}


# --- scheduled -------------------------------------------------------------------------------------------


@when_enabled(APP)
def close_overdue() -> int:
	closed = 0
	for sprint_id in frappe.db.sql(
		f"select id from `{SPRINTS}` where open_slot = 'active' and ends_at <= %s", utcnow(), pluck=True
	):
		closed += _close_one(sprint_id)
		frappe.db.commit()  # one account's sprint never waits for another's
	return closed


@when_enabled(APP)
def daily() -> None:
	from cloudy_flow import activity

	"""What was deleted more than 30 days ago goes for good; older cursors then receive everything again. A
	completed task deleted during a sprint that is still open stays until it ends: it counts in the result."""
	cutoff = utcnow() - dt.timedelta(days=TOMBSTONE_DAYS)
	top = 0
	for table in (TASKS, PROJECTS, SPRINTS):
		where = "deleted = 1 and updated < %s"
		if table == TASKS:
			where += f""" and (done_at is null or sprint is null or sprint not in (
				select id from `{SPRINTS}` where open_slot is not null))"""
		last = frappe.db.sql(f"select max(seq) from `{table}` where {where}", cutoff)[0][0]
		if last:
			if table == TASKS:
				_forget(frappe.db.sql(f"select id from `{TASKS}` where {where}", cutoff, pluck=True))
			frappe.db.sql(f"delete from `{table}` where {where}", cutoff)
			top = max(top, int(last))
	if last := frappe.db.sql(f"select max(left_seq) from `{PERSONS}` where left_at < %s", cutoff)[0][0]:
		frappe.db.sql(f"delete from `{PERSONS}` where left_at < %s", cutoff)
		top = max(top, int(last))
	activity.daily(cutoff)
	if top:
		frappe.db.set_default(FLOOR_KEY, str(max(top, int(frappe.db.get_default(FLOOR_KEY) or 0))))


def _forget(ids: list[str]) -> None:
	"""The shares, conversations and files of tasks that are gone for good."""
	from cloudy_flow import activity

	for n in range(0, len(ids), 500):
		some = tuple(ids[n : n + 500])
		frappe.db.sql(f"delete from `{collab.SHARE}` where app = %s and item in %s", (APP, some))
		frappe.db.sql(f"delete from `{PERSONS}` where item in %s and left_seq is null", (some,))
		activity.forget_tasks(some)


# --- platform hooks --------------------------------------------------------------------------------------


def footprint() -> dict[str, int]:
	ensure_tables()
	return {APP: int(frappe.db.sql(f"select count(*) from `{TASKS}` where deleted = 0")[0][0])}


def purge_account(user: str) -> None:
	from cloudy_flow import activity

	ensure_tables()
	written = activity.purge_account(user)
	seq = collab.next_seq(APP)
	# Sprints prepared for others stay theirs; those prepared for this person leave the administrator's devices.
	_release(user)
	told: set[str] = set()
	for row in frappe.db.sql(
		f"select id, created_by from `{SPRINTS}` where owner_user = %s", user, as_dict=True
	):
		if row["created_by"]:
			_leave(row["id"], row["created_by"], "sprint", seq)
			told.add(row["created_by"])
		frappe.db.sql(
			f"update `{TASKS}` set sprint = null, seq = %s where sprint = %s and owner_user != %s",
			(seq, row["id"], user),
		)
	# Tasks this person was given return to their owners (Core may have removed the shares already).
	for row in frappe.db.sql(
		f"""select t.id, t.owner_user from `{PERSONS}` p join `{TASKS}` t on t.id = p.item
		where p.user = %s and p.kind = 'task' and p.left_seq is null""",
		user,
		as_dict=True,
	):
		collab.remove_share(APP, row["id"], user)
		frappe.db.sql(f"update `{TASKS}` set seq = %s where id = %s", (seq, row["id"]))
		told.add(row["owner_user"])
	# Tasks of others in this person's projects stay theirs, without a project.
	for row in frappe.db.sql(f"select * from `{PROJECTS}` where owner_user = %s", user, as_dict=True):
		told |= _unlink(row, _members([row["id"]])[row["id"]], seq)
	# Tasks this person wrote disappear from the devices of everyone who saw them.
	mine = frappe.db.sql(f"select * from `{TASKS}` where owner_user = %s", user, as_dict=True)
	own = [r["id"] for r in mine]
	for item, users in _audiences(mine).items():
		collab.remove_item(APP, item)
		for person in users - {user}:
			_leave(item, person, "task", seq)
			told.add(person)
	for n in range(0, len(own), 500):
		activity.forget_tasks(tuple(own[n : n + 500]))
	for task_id in written.difference(own):
		if row := _by_id(TASKS, task_id):
			activity._touch(row, _given([task_id])[task_id], seq)
	frappe.db.sql(f"delete from `{PERSONS}` where user = %s", user)
	frappe.db.sql(
		f"delete r from `{RESULTS}` r join `{SPRINTS}` s on s.id = r.sprint where s.owner_user = %s", user
	)
	for table in (TASKS, PROJECTS, SPRINTS):
		frappe.db.sql(f"delete from `{table}` where owner_user = %s", user)
	translation.prune(APP)
	_announce(told - {user}, seq)
