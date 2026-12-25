"""A task's activity (D-208): what its people write to each other, the files they join, and what happened to it.

Everybody who sees the task (its owner and the people it is given to) reads and writes here, and nobody else: each
request asks `flow._task` again, so someone taken off a task loses its conversation and its files at once.

Messages keep the order of Flow's change numbers. The client chooses their ids, so one sent twice exists once. A new
entry raises the task's `activity` number, which travels with the task in `flow/changes`: an open conversation then
asks for its entries, and nothing else loads them.

A file is stored by Cloudy's own transfer service as a reference of the app "flow", which only this module opens
(`engine.SCOPED_APPS`): it is in no one's Drive or Lens, counts for whoever sent it, and every link to it is checked
against the task again when it is used (`ref_readable`). A deleted message or task keeps its files as long as it can
be restored, then `release` frees them.
"""

from __future__ import annotations

import datetime as dt
import json
import uuid

import frappe
from cloudy_core import collab, translation
from cloudy_core.api.router import ApiError
from cloudy_core.apps import enabled, when_enabled
from cloudy_core.collab import utc_iso, utcnow

from cloudy_flow import flow

MESSAGES = "flow_message"
FILES = "flow_attachment"
MAX_FILES = 10  # in one message
MAX_ENTRIES = 5000  # in one task
UNSENT_HOURS = 48  # a file whose message never came


def ensure_tables() -> None:
	frappe.db.sql_ddl(
		f"""create table if not exists `{MESSAGES}` (
			id char(36) character set ascii not null primary key,
			task char(36) character set ascii not null,
			user varchar(140) not null,
			kind varchar(10) character set ascii not null,
			body text null,
			detail text null,
			created datetime(6) not null,
			seq bigint unsigned not null,
			deleted_at datetime(6) null,
			key task_seq (task, seq),
			key user (user)
		) engine=InnoDB default charset=utf8mb4 collate=utf8mb4_unicode_ci"""
	)
	# `message` is null until the message is sent; `gone_at` is set when the stored file can be freed.
	frappe.db.sql_ddl(
		f"""create table if not exists `{FILES}` (
			id char(36) character set ascii not null primary key,
			task char(36) character set ascii not null,
			message char(36) character set ascii null,
			position tinyint unsigned not null default 0,
			user varchar(140) not null,
			upload varchar(140) null,
			ref varchar(140) null,
			filename varchar(255) not null,
			content_type varchar(140) not null,
			size bigint unsigned not null,
			created datetime(6) not null,
			gone_at datetime(6) null,
			key task (task),
			key message (message),
			key upload (upload),
			key ref (ref),
			key user (user),
			key gone (gone_at)
		) engine=InnoDB default charset=utf8mb4 collate=utf8mb4_unicode_ci"""
	)


# --- what happened ---------------------------------------------------------------------------------------


def log(
	task_id: str, user: str, kind: str, seq: int, body: str | None = None, id: str | None = None, **detail
):
	"""One entry, in the caller's transaction; the caller has locked the task and announces the change."""
	flow._insert(
		MESSAGES,
		{
			"id": id or str(uuid.uuid4()),
			"task": task_id,
			"user": user,
			"kind": kind,
			"body": body,
			"detail": json.dumps(detail, ensure_ascii=False) if detail else None,
			"created": utcnow(),
			"seq": seq,
		},
	)


def _touch(row: dict, others: list[str], seq: int) -> None:
	"""The task's people learn that its conversation changed; the task itself did not."""
	written = frappe.db.sql(
		f"select count(*) from `{MESSAGES}` where task = %s and kind = 'message' and deleted_at is null",
		row["id"],
	)[0][0]
	frappe.db.sql(
		f"update `{flow.TASKS}` set activity = %s, messages = %s, seq = %s where id = %s",
		(seq, written, seq, row["id"]),
	)
	flow._announce(flow._audience(row, others), seq)


# --- reading ---------------------------------------------------------------------------------------------


def entries(
	user: str, task_id: str, before: int | None = None, limit: int = 50, kind: str | None = None
) -> dict:
	"""The latest entries, oldest first; `before` (an entry's `seq`) gives those that precede it. `kind`: only the
	messages, or only what happened ("event")."""
	only = {"message": "and kind = 'message'", "event": "and kind != 'message'"}.get(kind, "")
	flow._task(task_id, user, lock=False)
	rows = frappe.db.sql(
		f"""select * from `{MESSAGES}` where task = %(task)s and deleted_at is null
		{"and seq < %(before)s" if before else ""} {only} order by seq desc, kind desc, id desc limit %(limit)s""",
		{"task": task_id, "before": before, "limit": limit + 1},
		as_dict=True,
	)
	more = len(rows) > limit
	if more:  # entries of one change stay together
		after = rows.pop()["seq"]
		rows = [r for r in rows if r["seq"] != after] or rows
	return {"entries": _views(rows[::-1], user), "more": more}


def _views(rows: list[dict], user: str) -> list[dict]:
	details = {r["id"]: json.loads(r["detail"]) if r["detail"] else {} for r in rows}
	names = flow._known(
		{r["user"] for r in rows} | {u for d in details.values() for u in d.get("people", [])}
	)
	files = _files([r["id"] for r in rows if r["kind"] == "message"], user)

	def person(u: str) -> dict:
		return {**names.get(u, flow.AWAY), "me": u == user}

	out = [
		{
			"id": r["id"],
			"kind": r["kind"],
			"author": person(r["user"]),
			"text": r["body"],
			"at": utc_iso(r["created"]),
			"seq": int(r["seq"]),
			"status": details[r["id"]].get("status"),
			"status_name": details[r["id"]].get("name"),
			"people": [person(u) for u in details[r["id"]].get("people", [])],
			"attachments": files.get(r["id"], []),
		}
		for r in rows
	]
	return translation.attach(flow.APP, "message", out)


def _files(messages: list[str], user: str) -> dict[str, list[dict]]:
	from cloudy_core.storage import media

	if not messages:
		return {}
	rows = frappe.db.sql(
		f"""select f.*, m.state, m.width, m.height from `{FILES}` f
		left join `tabCloudy Object Ref` r on r.name = f.ref left join `tabCloudy Media Item` m on m.name = r.`blob`
		where f.message in %s and f.gone_at is null order by f.position""",
		(tuple(messages),),
		as_dict=True,
	)
	links = media.links_for_refs(user, [r["ref"] for r in rows if r["ref"]])
	out: dict[str, list[dict]] = {}
	for r in rows:
		out.setdefault(r["message"], []).append(file_view(r, links.get(r["ref"], {})))
	return out


def file_view(r: dict, links: dict) -> dict:
	return {
		"id": r["id"],
		"filename": r["filename"],
		"content_type": r["content_type"],
		"size": int(r["size"]),
		"width": int(r.get("width") or 0) or None,
		"height": int(r.get("height") or 0) or None,
		"thumb": links.get("thumb"),
		"preview": links.get("preview"),
		"doc": links.get("doc"),
		"preparing": r.get("state") in ("pending", "processing"),
	}


# --- writing ---------------------------------------------------------------------------------------------


def post(user: str, task_id: str, body: dict) -> dict:
	row, others = flow._task(task_id, user)
	found = frappe.db.sql(f"select * from `{MESSAGES}` where id = %s", body["id"], as_dict=True)
	if found:
		if found[0]["user"] != user or found[0]["task"] != task_id or found[0]["kind"] != "message":
			raise ApiError(409, "id_taken", "This id is already used", field="id")
		return _views(found, user)[0]  # sent again after its answer was lost
	text = (body.get("text") or "").strip() or None
	wanted = list(dict.fromkeys(body.get("attachments") or []))
	if not text and not wanted:
		raise flow._invalid("text", "Some text or a file is required")
	if frappe.db.sql(f"select count(*) from `{MESSAGES}` where task = %s", task_id)[0][0] >= MAX_ENTRIES:
		raise ApiError(409, "too_many_messages", f"At most {MAX_ENTRIES} entries in a task")
	if wanted:
		ready = frappe.db.sql(
			f"""select id from `{FILES}` where id in %s and task = %s and user = %s and message is null
			and ref is not null and gone_at is null for update""",
			(tuple(wanted), task_id, user),
			pluck=True,
		)
		if len(ready) != len(wanted):
			raise ApiError(409, "attachment_not_ready", "A file is not on the server yet")
	seq = collab.next_seq(flow.APP)
	log(task_id, user, "message", seq, text, body["id"])
	translation.refresh(flow.APP, "message", [body["id"]])
	for n, file in enumerate(wanted):
		frappe.db.sql(
			f"update `{FILES}` set message = %s, position = %s where id = %s", (body["id"], n, file)
		)
	_touch(row, others, seq)
	return _views(frappe.db.sql(f"select * from `{MESSAGES}` where id = %s", body["id"], as_dict=True), user)[
		0
	]


def set_deleted(user: str, task_id: str, message: str, deleted: bool) -> None:
	"""One's own message, for everybody; it can be brought back for as long as a deleted task can."""
	row, others = flow._task(task_id, user)
	found = frappe.db.sql(
		f"select user, deleted_at from `{MESSAGES}` where id = %s and task = %s and kind = 'message' for update",
		(message, task_id),
		as_dict=True,
	)
	if not found or (found[0]["user"] != user and found[0]["deleted_at"]):
		raise ApiError(404, "not_found", "No such message")
	if found[0]["user"] != user:
		raise ApiError(403, "read_only", "Only the person who wrote a message can delete it")
	if bool(found[0]["deleted_at"]) == deleted:
		return
	frappe.db.sql(
		f"update `{MESSAGES}` set deleted_at = %s where id = %s", (utcnow() if deleted else None, message)
	)
	_touch(row, others, collab.next_seq(flow.APP))


# --- files -----------------------------------------------------------------------------------------------


def start_file(user: str, task_id: str, body: dict) -> dict:
	"""A transfer ticket for a file of this task, or `completed` when Cloudy already holds it. Asking again with the
	same id continues: the file exists once however often the request is repeated."""
	from cloudy_core.api.storage import UPLOADS_PATH, _device_epoch, clean_content_type, clean_filename
	from cloudy_core.storage import engine

	flow._task(task_id, user, lock=False)
	found = _file_row(body["id"])
	if found:
		if found["user"] != user or found["task"] != task_id or found["gone_at"]:
			raise ApiError(409, "id_taken", "This id is already used", field="id")
		if found["ref"]:
			return {"status": "completed"}
		if found["upload"]:
			engine.cancel_upload(user, found["upload"])  # its ticket is lost: this one replaces it
	name, content_type = clean_filename(body["filename"]), clean_content_type(body.get("content_type"))
	values = {"filename": name, "content_type": content_type, "size": body["size"]}
	if not found:
		waiting = frappe.db.sql(
			f"select count(*) from `{FILES}` where user = %s and message is null and gone_at is null", user
		)[0][0]
		if waiting >= 100:
			raise ApiError(429, "too_many_uploads", "Too many files waiting for their message")
		flow._insert(FILES, {"id": body["id"], "task": task_id, "user": user, "created": utcnow(), **values})
	device, epoch = _device_epoch()
	result = engine.create_upload(
		user, device, epoch, flow.APP, name, body["size"], content_type, body.get("sha256")
	)
	if result.get("deduplicated"):
		_set_file(body["id"], {"ref": result["ref"]["id"], "upload": None})
		return {"status": "completed"}
	_set_file(body["id"], {**values, "upload": result["upload_id"]})
	return {
		"status": "ticketed",
		"upload_id": result["upload_id"],
		"ticket": result["ticket"],
		"expires_at": result["expires_at"],
		"endpoint": UPLOADS_PATH,
	}


def _file_row(file: str) -> dict | None:
	rows = frappe.db.sql(f"select * from `{FILES}` where id = %s for update", file, as_dict=True)
	return rows[0] if rows else None


def _set_file(file: str, values: dict) -> None:
	sets = ", ".join(f"`{k}` = %s" for k in values)
	frappe.db.sql(f"update `{FILES}` set {sets} where id = %s", (*values.values(), file))


def download(user: str, file: str, attachment: bool) -> dict:
	"""A link to the file for someone who sees its task; the transfer service has it checked again when it is used."""
	from cloudy_core.api.storage import download_link

	row = frappe.db.sql(f"select ref, filename from `{FILES}` where id = %s", file, as_dict=True)
	if not row or not row[0]["ref"] or not ref_readable(row[0]["ref"], user):
		raise ApiError(404, "not_found", "No such file")
	ref = frappe.db.get_value(
		"Cloudy Object Ref", row[0]["ref"], ["name", "blob", "filename", "content_type"], as_dict=True
	)
	return download_link(user, ref, attachment, filename=row[0]["filename"])


def discard_file(user: str, file: str) -> None:
	"""A file taken out of a message before it was sent."""
	frappe.db.sql(
		f"""update `{FILES}` set gone_at = %s where id = %s and user = %s and message is null and gone_at is null""",
		(utcnow(), file, user),
	)


# --- platform hooks --------------------------------------------------------------------------------------


def on_upload_committed(upload_id: str, ref, user: str, app: str) -> None:
	"""The bytes arrived. Refused when the person was taken off the task meanwhile: nothing is stored."""
	if app != flow.APP:
		return
	row = frappe.db.sql(f"select * from `{FILES}` where upload = %s for update", upload_id, as_dict=True)
	if not row or row[0]["gone_at"] or row[0]["ref"]:
		raise ApiError(409, "upload_refused", "This file is no longer expected")
	flow._task(row[0]["task"], user, lock=False)
	_set_file(row[0]["id"], {"ref": ref.name})


def ref_readable(ref_id: str, user: str) -> bool:
	"""May this person open the file now? They see its task, and its message is still there."""
	if not enabled(flow.APP):
		return False
	rows = frappe.db.sql(
		f"""select t.id, t.owner_user, t.project from `{FILES}` f join `{flow.TASKS}` t on t.id = f.task and t.deleted = 0
		left join `{MESSAGES}` m on m.id = f.message
		where f.ref = %(ref)s and f.gone_at is null
			and ((f.message is null and f.user = %(user)s) or (m.id is not null and m.deleted_at is null))""",
		{"ref": ref_id, "user": user},
		as_dict=True,
	)
	return any(user in users for users in flow._audiences(rows).values())


def on_media_ready(blob: str, item: dict | None = None) -> None:
	"""A picture's or document's preview is ready: open conversations show it."""
	tasks = frappe.db.sql(
		f"""select distinct f.task from `{FILES}` f join `tabCloudy Object Ref` r on r.name = f.ref
		where r.`blob` = %s and f.message is not null and f.gone_at is null""",
		blob,
		pluck=True,
	)
	for task_id in tasks:
		row = flow._by_id(flow.TASKS, task_id)
		if row and not row["deleted"]:
			_touch(row, flow._given([task_id])[task_id], collab.next_seq(flow.APP))


def logical_usage() -> tuple[str, str]:
	return flow.APP, f"select coalesce(sum(size), 0) from `{FILES}` where user = %(user)s and ref is not null"


# --- deletion --------------------------------------------------------------------------------------------


def forget_tasks(ids: tuple[str, ...]) -> None:
	"""Tasks that are gone for good."""
	frappe.db.sql(f"delete from `{MESSAGES}` where task in %s", (ids,))
	frappe.db.sql(f"update `{FILES}` set gone_at = %s where task in %s and gone_at is null", (utcnow(), ids))


def daily(cutoff: dt.datetime) -> None:
	old = frappe.db.sql(f"select id from `{MESSAGES}` where deleted_at < %s", cutoff, pluck=True)
	for n in range(0, len(old), 500):
		some = tuple(old[n : n + 500])
		frappe.db.sql(
			f"update `{FILES}` set gone_at = %s where message in %s and gone_at is null", (utcnow(), some)
		)
		frappe.db.sql(f"delete from `{MESSAGES}` where id in %s", (some,))
	frappe.db.sql(
		f"update `{FILES}` set gone_at = %s where message is null and gone_at is null and created < %s",
		(utcnow(), utcnow() - dt.timedelta(hours=UNSENT_HOURS)),
	)


@when_enabled(flow.APP)
def release(limit: int = 500) -> int:
	"""Frees the stored files of what is gone for good, each in its own transaction."""
	from cloudy_core.storage import engine

	@engine.transactional
	def free(file: str, user: str, ref: str | None) -> None:
		if ref and frappe.db.exists("Cloudy Object Ref", ref):
			engine.drop_ref(user, ref, release=True)
		frappe.db.sql(f"delete from `{FILES}` where id = %s", file)

	rows = frappe.db.sql(
		f"select id, user, ref from `{FILES}` where gone_at is not null order by gone_at limit %s", limit
	)
	for row in rows:
		free(*row)
		frappe.db.commit()
	return len(rows)


def purge_account(user: str) -> set[str]:
	"""What the person wrote and sent, everywhere; Core then frees their stored files. Returns the tasks concerned."""
	tasks = set(frappe.db.sql(f"select distinct task from `{MESSAGES}` where user = %s", user, pluck=True))
	frappe.db.sql(f"delete from `{FILES}` where user = %s", user)
	frappe.db.sql(f"delete from `{MESSAGES}` where user = %s", user)
	return tasks
