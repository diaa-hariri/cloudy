"""Text layer of stored PDFs, read by the office worker (media task "doctext", contract 12, D-182).

An app asks for the text of one of its files (Drive: a scanned document, for its name suggestion). The office
worker, which already handles untrusted documents in its sandbox, reads the PDF's text layer with poppler and
returns its lines with their position and size; Core never parses the PDF itself. The result is handed to the
asking app through the `cloudy_doctext_ready` hook and is not stored: only what the app derives from it is
kept (a name, never the text).

The same queue renders the pages of a PDF without a text layer as pictures (task "docpages", contract 13, D-194),
for Smart Scan to read with the OCR worker: the office worker publishes them under derived/.scanpages/<job>/ for
an hour and the asking app receives how many there are through the `cloudy_docpages_ready` hook.

Lens asks the media worker how a video was written, with a few of its frames, the same way (task "looks", contract 14,
D-217, hook `cloudy_looks_ready`); those jobs go to idle thumbnail lanes only.
"""

from __future__ import annotations

import uuid

import frappe
from frappe.utils import add_to_date, cint, flt, now_datetime

from cloudy_core.storage import layout as storage_layout

TABLE = "cloudy_doctext"
MAX_ATTEMPTS = 3
LEASE_MINUTES = 3
MAX_PAGES = 8
MAX_LINES = 400  # per page
MAX_TEXT = 300
TASKS = ("doctext", "docpages", "looks")
HOOKS = {t: f"cloudy_{t}_ready" for t in TASKS}


def ensure_table() -> None:
	frappe.db.sql_ddl(
		f"""create table if not exists `{TABLE}` (
			name char(36) character set ascii not null primary key,
			app varchar(32) not null,
			subject varchar(140) not null,
			owner_user varchar(140) not null,
			object_key varchar(140) not null,
			state varchar(16) not null default 'pending',
			attempts int not null default 0,
			leased_until datetime(6) null,
			created datetime(6) not null,
			task varchar(16) character set ascii not null default 'doctext',
			unique key subject (app, subject),
			key waiting (state, created)
		) engine=InnoDB default charset=utf8mb4 collate=utf8mb4_unicode_ci"""
	)
	if not frappe.db.sql(f"show columns from `{TABLE}` like 'task'"):  # tables made before D-194
		frappe.db.sql_ddl(
			f"alter table `{TABLE}` add column task varchar(16) character set ascii not null default 'doctext'"
		)


def request(app: str, subject: str, owner_user: str, object_key: str, task: str = "doctext") -> str:
	"""Queue a read of `object_key`'s text layer (or, with task "docpages", the rendering of its pages) for
	`subject` (one pending job per subject)."""
	if task not in TASKS:
		raise ValueError(task)
	ensure_table()
	job = str(uuid.uuid4())
	frappe.db.sql(
		f"""insert into `{TABLE}` (name, app, subject, owner_user, object_key, created, task)
		values (%s, %s, %s, %s, %s, %s, %s)
		on duplicate key update object_key = values(object_key), task = values(task), state = 'pending',
			attempts = 0, leased_until = null""",
		(job, app, subject, owner_user, object_key, now_datetime(), task),
	)
	return frappe.db.sql(f"select name from `{TABLE}` where app = %s and subject = %s", (app, subject))[0][0]


def claim(now, allowed=TASKS) -> list[dict]:
	tasks = tuple(t for t in TASKS if t in allowed)
	if not tasks:
		return []
	ensure_table()
	rows = frappe.db.sql(
		f"""select d.name, d.task, d.object_key, b.storage_path, b.size from `{TABLE}` d
		join `tabCloudy Blob` b on b.object_key = d.object_key and b.state = 'committed'
		where d.task in %(tasks)s and d.attempts < %(max)s
			and (d.state = 'pending' or (d.state = 'processing' and d.leased_until < %(now)s))
		order by d.created limit 1 for update skip locked""",
		{"max": MAX_ATTEMPTS, "now": now, "tasks": tasks},
		as_dict=True,
	)
	for r in rows:
		frappe.db.sql(
			f"""update `{TABLE}` set state = 'processing', leased_until = %s, attempts = attempts + 1
			where name = %s""",
			(add_to_date(now, minutes=LEASE_MINUTES), r.name),
		)
	return [
		{
			"job": r.name,
			"task": r.task,
			"object_key": r.object_key,
			"object_path": storage_layout.effective(r.object_key, r.storage_path),
			"kind": "video" if r.task == "looks" else "document",
			"content_type": "video/mp4" if r.task == "looks" else "application/pdf",
			"size": cint(r.size),
		}
		for r in rows
	]


def clean(raw) -> dict:
	"""The worker's answer, bounded: {"pages": [{"w", "h", "lines": [{"t", "x", "y", "w", "s"}]}]}."""
	pages = []
	for page in (raw.get("pages") if isinstance(raw, dict) else None) or []:
		if len(pages) >= MAX_PAGES or not isinstance(page, dict):
			break
		lines = []
		for line in page.get("lines") or []:
			if len(lines) >= MAX_LINES or not isinstance(line, dict):
				break
			text = " ".join(str(line.get("t") or "").split())[:MAX_TEXT]
			if not text:
				continue
			try:
				lines.append(
					{
						"t": text,
						"x": round(flt(line.get("x")), 1),
						"y": round(flt(line.get("y")), 1),
						"w": round(flt(line.get("w")), 1),
						"s": round(flt(line.get("s")), 1),
					}
				)
			except TypeError, ValueError:
				continue
		pages.append({"w": round(flt(page.get("w")), 1), "h": round(flt(page.get("h")), 1), "lines": lines})
	return {"pages": pages}


def _row(job: str):
	ensure_table()
	row = frappe.db.sql(f"select * from `{TABLE}` where name = %s for update", job, as_dict=True)
	return row[0] if row and row[0].state == "processing" else None


def _hand_over(row, result: dict | None) -> None:
	hook = HOOKS[row.task]
	for path in frappe.get_hooks(hook) or []:
		try:
			frappe.get_attr(path)(row.app, row.subject, row.owner_user, result)
		except Exception:
			frappe.log_error(title=f"Cloudy {row.task} hook failed")


def done(job: str, raw) -> None:
	row = _row(job)
	if not row:
		return  # lease lost or the request was withdrawn
	frappe.db.sql(f"delete from `{TABLE}` where name = %s", job)
	if row.task == "docpages":
		# The pages' folder is named by the job: the app reads them from there.
		rendered = max(0, min(cint((raw or {}).get("rendered")), MAX_PAGES))
		_hand_over(row, {"job": row.name, "rendered": rendered})
	elif row.task == "looks":
		rendered = max(0, min(cint((raw or {}).get("rendered")), MAX_PAGES))
		_hand_over(row, {"job": row.name, "rendered": rendered, "look": (raw or {}).get("look")})
	else:
		_hand_over(row, clean(raw or {}))


def failed(job: str, permanent: bool) -> None:
	row = _row(job)
	if not row:
		return
	if permanent or cint(row.attempts) >= MAX_ATTEMPTS:
		frappe.db.sql(f"delete from `{TABLE}` where name = %s", job)
		_hand_over(row, None)  # the app keeps its fallback (Drive: the scan keeps its timestamp name)
	else:
		frappe.db.sql(f"update `{TABLE}` set state = 'pending', leased_until = null where name = %s", job)


def release(job: str) -> None:
	ensure_table()
	frappe.db.sql(
		f"""update `{TABLE}` set state = 'pending', leased_until = null, attempts = greatest(attempts - 1, 0)
		where name = %s and state = 'processing'""",
		job,
	)


def withdraw(app: str, subject: str) -> None:
	"""The subject is gone (deleted file): its pending read is dropped."""
	ensure_table()
	frappe.db.sql(f"delete from `{TABLE}` where app = %s and subject = %s", (app, subject))
