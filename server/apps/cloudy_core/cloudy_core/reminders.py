"""Reminders for Agenda and Tempo (D-190): one table, one job every minute, through Cloudy's notifications.

An app replaces the pending reminders of an item whenever the item changes (`replace`), one row per person,
occurrence and offset. The row key (app, item, occurrence, user, offset) is unique, so a retry, a second
worker or a restart can never send the same reminder twice; an edit that moves an appointment changes its
occurrence key and so schedules a new reminder.

`run` takes the due rows of apps that are on. After downtime it catches up once: of several missed offsets
for the same occurrence only the latest is sent, and a reminder whose moment has passed (`expires_at`, e.g.
the start of an appointment) is dropped. Rows of an app that is off stay pending and are judged by the same
rules when it is turned back on. What the notification says is decided by the app (hook
`cloudy_reminder_due`, one per app id); it may return None when the item no longer needs a reminder.
"""

from __future__ import annotations

import datetime as dt

import frappe

from cloudy_core.collab import utcnow

TABLE = "cloudy_reminder"
BATCH = 200


def ensure_table() -> None:
	frappe.db.sql_ddl(
		f"""create table if not exists `{TABLE}` (
			id bigint unsigned not null auto_increment primary key,
			app varchar(16) character set ascii not null,
			item varchar(64) character set ascii not null,
			occurrence varchar(40) character set ascii not null,
			user varchar(140) not null,
			offset_minutes int not null,
			due_at datetime(6) not null,
			expires_at datetime(6) null,
			state varchar(8) character set ascii not null default 'pending',
			sent_at datetime(6) null,
			unique key once (app, item, occurrence, user, offset_minutes),
			key due (state, due_at),
			key by_item (app, item),
			key by_user (user)
		) engine=InnoDB default charset=utf8mb4 collate=utf8mb4_unicode_ci"""
	)


def replace(app: str, item: str, rows: list[dict]) -> int:
	"""The pending reminders of an item become `rows` ({occurrence, user, offset_minutes, due_at, expires_at}).
	Rows already sent keep their key, so the same reminder is not scheduled again. Returns the rows added."""
	ensure_table()
	frappe.db.sql(f"delete from `{TABLE}` where app = %s and item = %s and state = 'pending'", (app, item))
	added = 0
	for r in rows:
		frappe.db.sql(
			f"""insert ignore into `{TABLE}` (app, item, occurrence, user, offset_minutes, due_at, expires_at)
			values (%s, %s, %s, %s, %s, %s, %s)""",
			(
				app,
				item,
				r["occurrence"],
				r["user"],
				int(r["offset_minutes"]),
				r["due_at"],
				r.get("expires_at"),
			),
		)
		added += int(frappe.db.sql("select row_count()")[0][0])
	return added


def clear(app: str, item: str) -> None:
	ensure_table()
	frappe.db.sql(f"delete from `{TABLE}` where app = %s and item = %s", (app, item))


def pending(app: str, item: str) -> list[dict]:
	ensure_table()
	return frappe.db.sql(
		f"""select occurrence, user, offset_minutes, due_at, expires_at from `{TABLE}`
		where app = %s and item = %s and state = 'pending' order by due_at""",
		(app, item),
		as_dict=True,
	)


def purge_user(user: str) -> None:
	ensure_table()
	frappe.db.sql(f"delete from `{TABLE}` where user = %s", user)


def _handlers() -> dict[str, str]:
	out: dict[str, str] = {}
	for entry in frappe.get_hooks("cloudy_reminder_due"):
		app, _, path = entry.partition(":")
		out[app] = path
	return out


def run(now: dt.datetime | None = None) -> dict:
	"""Sends what is due (scheduler, every minute). Returns counts, for tests and logs."""
	from cloudy_core import apps
	from cloudy_core.notifications import notify

	ensure_table()
	now = now or utcnow()
	handlers = _handlers()
	on = [a for a in handlers if apps.enabled(a)]
	counts = {"sent": 0, "skipped": 0}
	if not on:
		return counts
	rows = frappe.db.sql(
		f"""select id, app, item, occurrence, user, offset_minutes, due_at, expires_at from `{TABLE}`
		where state = 'pending' and due_at <= %s and app in %s
		order by due_at limit {BATCH} for update skip locked""",
		(now, tuple(on)),
		as_dict=True,
	)
	# Of several due offsets for one occurrence and person, only the latest is worth sending.
	latest: dict[tuple, dict] = {}
	for r in rows:
		key = (r.app, r.item, r.occurrence, r.user)
		if key not in latest or r.due_at >= latest[key].due_at:
			latest[key] = r
	send_ids = {r.id for r in latest.values()}
	for r in rows:
		message = None
		if r.id in send_ids and not (r.expires_at and r.expires_at <= now):
			try:
				message = frappe.get_attr(handlers[r.app])(r)
			except Exception:
				frappe.log_error(title=f"Cloudy reminder {r.app} {r.item} failed")
		if message:
			kind, params, link = message
			notify(r.user, kind, params, link)
		state = "sent" if message else "skipped"
		frappe.db.sql(f"update `{TABLE}` set state = %s, sent_at = %s where id = %s", (state, now, r.id))
		counts[state] += 1
	return counts


def purge_old(days: int = 120) -> None:
	"""Sent and skipped rows are kept a while (they stop duplicates after a restore of recent state)."""
	ensure_table()
	frappe.db.sql(
		f"delete from `{TABLE}` where state <> 'pending' and sent_at < %s",
		utcnow() - dt.timedelta(days=days),
	)
