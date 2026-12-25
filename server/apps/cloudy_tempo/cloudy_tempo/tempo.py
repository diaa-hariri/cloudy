"""Tempo: what must not be forgotten, once or again and again (D-190).

An item has a title, a first due date, an optional repetition (every n days, weeks, months or years, until a
date), an optional amount and the days before which to be told. Tempo records that something was done or
paid; it is never connected to a bank or a payment service.

Each due date of a series is an occurrence. Only the current one is open: completing it ("done" or "paid")
writes it to the history and moves the item to the next date; Undo reopens it. Snoozing moves the current
occurrence only, never the series. An occurrence whose date has passed stays open and overdue until it is
completed. Dates follow the calendar (dateutil `rrule`): the 31st falls on the last day of shorter months,
29 February on the 28th outside leap years; reminders are wall-clock times in the item's zone, so they keep
their hour across clock changes. Reminders go through Core (`reminders`): the occurrence key includes the
snoozed date, so a snooze schedules a new reminder and a completed occurrence is never reminded again.

Smart Scan (D-192): a reminder read from a document can be saved as a draft while its due date or title is
missing: it has no occurrence, no reminders and is not shared until completed. `document` links the scanned
document in Drive (each viewer's own Drive permission decides whether it opens); `scan_fp` recognises a second
scan of the same document. Nothing read from a document ever marks an item paid.
"""

from __future__ import annotations

import datetime as dt
import uuid
from decimal import Decimal

import frappe
from cloudy_core import collab, reminders, translation
from cloudy_core.api.router import ApiError
from cloudy_core.apps import when_enabled
from cloudy_core.collab import utc_iso, utcnow
from cloudy_core.timeutil import utc_to_wall, valid_zone, wall_to_utc
from dateutil.rrule import DAILY, MONTHLY, WEEKLY, YEARLY, rrule

APP = "tempo"
ITEMS = "tempo_item"
OCCURRENCES = "tempo_occurrence"
EVENT = "tempo_changed"
FREQS = {"daily": DAILY, "weekly": WEEKLY, "monthly": MONTHLY, "yearly": YEARLY}
STATUSES = ("done", "paid")
REMIND_DAYS = (0, 1, 3, 7, 14, 30)
DEFAULT_REMIND = (1,)
HISTORY = 50


def ensure_tables() -> None:
	frappe.db.sql_ddl(
		f"""create table if not exists `{ITEMS}` (
			id char(36) character set ascii not null primary key,
			owner_user varchar(140) not null,
			title varchar(140) not null,
			notes varchar(2000) null,
			amount decimal(14,2) null,
			currency char(3) character set ascii null,
			anchor date null,
			freq varchar(8) character set ascii null,
			`interval` smallint unsigned not null default 1,
			until date null,
			next_date date null,
			remind_days varchar(32) character set ascii not null default '',
			remind_time char(5) character set ascii not null default '09:00',
			time_zone varchar(64) character set ascii not null,
			created datetime(6) not null,
			updated datetime(6) not null,
			updated_by varchar(140) null,
			seq bigint unsigned not null,
			deleted tinyint not null default 0,
			draft tinyint not null default 0,
			document varchar(140) null,
			scan_fp char(64) character set ascii null,
			key owner_next (owner_user, deleted, next_date),
			key scan (owner_user, scan_fp)
		) engine=InnoDB default charset=utf8mb4 collate=utf8mb4_unicode_ci"""
	)
	columns = set(
		frappe.db.sql(
			"select column_name from information_schema.columns where table_schema = database() and table_name = %s",
			ITEMS,
			pluck=True,
		)
	)
	if "draft" not in columns:  # tables from before Smart Scan (D-192)
		frappe.db.sql_ddl(
			f"""alter table `{ITEMS}` add column draft tinyint not null default 0,
			add column document varchar(140) null, add column scan_fp char(64) character set ascii null,
			modify anchor date null, add key scan (owner_user, scan_fp)"""
		)
	frappe.db.sql_ddl(
		f"""create table if not exists `{OCCURRENCES}` (
			item char(36) character set ascii not null,
			occ_date date not null,
			status varchar(8) character set ascii not null,
			snoozed_to date null,
			completed_at datetime(6) null,
			completed_by varchar(140) null,
			primary key (item, occ_date),
			key item_status (item, status)
		) engine=InnoDB default charset=utf8mb4 collate=utf8mb4_unicode_ci"""
	)


# --- calendar rules --------------------------------------------------------------------------------------


def series(anchor: dt.date, freq: str | None, interval: int = 1, until: dt.date | None = None):
	"""The due dates of an item as an rrule (None for a one-time item)."""
	if not freq:
		return None
	start = dt.datetime.combine(anchor, dt.time())
	end = dt.datetime.combine(until, dt.time()) if until else None
	kw: dict = {"interval": interval, "dtstart": start, "until": end}
	if freq == "monthly" and anchor.day > 28:
		# The 29th to 31st: that day, or the last day of a shorter month.
		kw.update(bymonthday=tuple(range(28, anchor.day + 1)), bysetpos=-1)
	elif freq == "yearly" and (anchor.month, anchor.day) == (2, 29):
		kw.update(bymonth=2, bymonthday=(28, 29), bysetpos=-1)
	elif freq == "monthly":
		kw.update(bymonthday=anchor.day)
	elif freq == "yearly":
		kw.update(bymonth=anchor.month, bymonthday=anchor.day)
	return rrule(FREQS[freq], **kw)


def next_after(row: dict, after: dt.date | None) -> dt.date | None:
	"""The first due date after `after` (inclusive of the anchor when `after` is None)."""
	if row.get("draft") or row["anchor"] is None:
		return None  # a draft has no occurrence yet
	rule = series(row["anchor"], row["freq"], int(row["interval"] or 1), row["until"])
	if rule is None:
		return row["anchor"] if after is None or after < row["anchor"] else None
	if after is None:
		first = rule.after(dt.datetime.combine(row["anchor"], dt.time()), inc=True)
	else:
		first = rule.after(dt.datetime.combine(after, dt.time()), inc=False)
	return first.date() if first else None


def today_in(zone: str) -> dt.date:
	return utc_to_wall(utcnow(), zone).date()


# --- input -----------------------------------------------------------------------------------------------


def _date(value, field: str) -> dt.date:
	try:
		return dt.date.fromisoformat(value)
	except TypeError, ValueError:
		raise ApiError(400, "validation_error", "Expected a date", field=field) from None


def _repeat(value) -> dict:
	if not value:
		return {"freq": None, "interval": 1, "until": None}
	return {
		"freq": value["freq"],
		"interval": int(value.get("interval") or 1),
		"until": _date(value["until"], "repeat.until") if value.get("until") else None,
	}


def _amount(value) -> Decimal | None:
	if value is None:
		return None
	return Decimal(str(value)).quantize(Decimal("0.01"))


def _remind(value) -> str:
	days = DEFAULT_REMIND if value is None else sorted({int(d) for d in value})
	if any(d not in REMIND_DAYS for d in days):
		raise ApiError(
			400, "validation_error", "Reminders are 0, 1, 3, 7, 14 or 30 days before", field="remind_days"
		)
	return ",".join(str(d) for d in days)


def _title(value) -> str:
	title = " ".join((value or "").split())
	if not title:
		raise ApiError(400, "validation_error", "A title is required", field="title")
	return title[:140]


def _zone(name) -> str:
	try:
		valid_zone(name)
	except ValueError:
		raise ApiError(400, "validation_error", "Unknown time zone", field="time_zone") from None
	return name


# --- reading ---------------------------------------------------------------------------------------------


def _row(item_id: str, for_update: bool = False) -> dict:
	rows = frappe.db.sql(
		f"select * from `{ITEMS}` where id = %s and deleted = 0 {'for update' if for_update else ''}",
		item_id,
		as_dict=True,
	)
	if not rows:
		raise ApiError(404, "not_found", "No such reminder")
	return rows[0]


def access(item_id: str, user: str, need: str = "viewer", for_update: bool = False) -> tuple[dict, str]:
	row = _row(item_id, for_update)
	role = collab.role_of(APP, item_id, row["owner_user"], user)
	if not role:
		raise ApiError(404, "not_found", "No such reminder")
	if need == "editor" and role == "viewer":
		raise ApiError(403, "read_only", "You can see this reminder but not change it")
	if need == "owner" and role != "owner":
		raise ApiError(403, "owner_only", "Only the person who created it can do this")
	return row, role


def _snoozes(ids: list[str]) -> dict[tuple, dt.date]:
	if not ids:
		return {}
	return {
		(r[0], r[1]): r[2]
		for r in frappe.db.sql(
			f"select item, occ_date, snoozed_to from `{OCCURRENCES}` where item in %s and status = 'open'",
			(tuple(ids),),
		)
	}


def _last_done(ids: list[str]) -> dict[str, dict]:
	if not ids:
		return {}
	out = {}
	for r in frappe.db.sql(
		f"""select o.item, o.occ_date, o.status, o.completed_at, o.completed_by from `{OCCURRENCES}` o
		join (select item, max(occ_date) d from `{OCCURRENCES}` where item in %s and status in ('done', 'paid')
		group by item) m on m.item = o.item and m.d = o.occ_date""",
		(tuple(ids),),
		as_dict=True,
	):
		out[r["item"]] = r
	return out


def _number(q):
	if q is None:
		return None
	value = float(q)  # the database driver may give a Decimal or a float
	return int(value) if value.is_integer() else value


def view(
	row: dict,
	role: str,
	people: dict,
	shared: list[dict],
	snoozed: dt.date | None,
	last: dict | None,
	document: dict | None = None,
) -> dict:
	nxt = row["next_date"]
	due = snoozed or nxt
	today = today_in(row["time_zone"])
	return {
		"id": row["id"],
		"title": row["title"],
		"notes": row["notes"],
		"amount": _number(row["amount"]),
		"currency": row["currency"],
		"anchor": row["anchor"].isoformat() if row["anchor"] else None,
		"repeat": (
			{
				"freq": row["freq"],
				"interval": int(row["interval"]),
				"until": row["until"].isoformat() if row["until"] else None,
			}
			if row["freq"]
			else None
		),
		"occurrence": nxt.isoformat() if nxt else None,
		"due": due.isoformat() if due else None,
		"snoozed": bool(snoozed),
		"days_left": (due - today).days if due else None,
		"finished": nxt is None and not row.get("draft"),
		"draft": bool(row.get("draft")),
		"document": document,
		"last": (
			{
				"occurrence": last["occ_date"].isoformat(),
				"status": last["status"],
				"at": utc_iso(last["completed_at"]),
				"by": people.get(last["completed_by"]),
			}
			if last
			else None
		),
		"remind_days": [int(d) for d in row["remind_days"].split(",") if d],
		"remind_time": row["remind_time"],
		"time_zone": row["time_zone"],
		"role": role,
		"owner": people.get(row["owner_user"]),
		"people": [{**people[s["user"]], "role": s["role"]} for s in shared if s["user"] in people],
		"updated_at": utc_iso(row["updated"]),
		"seq": int(row["seq"]),
	}


def _views(rows: list[dict], user: str) -> list[dict]:
	from cloudy_core.docintel import documents

	docs = documents.views(user, [r.get("document") for r in rows])
	ids = [r["id"] for r in rows]
	shared = collab.shares(APP, ids)
	snoozes = _snoozes(ids)
	last = _last_done(ids)
	people = collab.persons(
		[r["owner_user"] for r in rows]
		+ [s["user"] for v in shared.values() for s in v]
		+ [v["completed_by"] for v in last.values()]
	)
	out = []
	for r in rows:
		role = (
			"owner"
			if r["owner_user"] == user
			else next(s["role"] for s in shared[r["id"]] if s["user"] == user)
		)
		out.append(
			view(
				r,
				role,
				people,
				shared[r["id"]],
				snoozes.get((r["id"], r["next_date"])),
				last.get(r["id"]),
				docs.get(r.get("document")),
			)
		)
	return translation.attach(APP, "item", out)


def items_for(user: str, drafts: bool = False) -> dict:
	"""Drafts only when asked: clients from before Smart Scan expect every reminder to have a date."""
	shared = list(collab.shared_with(APP, user))
	who = "(owner_user = %s or id in %s)" if shared else "owner_user = %s"
	rows = frappe.db.sql(
		f"select * from `{ITEMS}` where deleted = 0 and {who} {'' if drafts else 'and draft = 0'} "
		"order by next_date is null, next_date, created limit 1000",
		(user, tuple(shared)) if shared else (user,),
		as_dict=True,
	)
	items = _views(rows, user)
	items.sort(key=lambda i: (i["due"] is None, i["due"] or "", i["title"]))
	return {"items": items, "seq": collab.current_seq(APP)}


def get(item_id: str, user: str) -> dict:
	row, _role = access(item_id, user)
	item = _views([row], user)[0]
	history = frappe.db.sql(
		f"""select occ_date, status, completed_at, completed_by from `{OCCURRENCES}`
		where item = %s and status in ('done', 'paid') order by occ_date desc limit {HISTORY}""",
		item_id,
		as_dict=True,
	)
	people = collab.persons([h["completed_by"] for h in history])
	item["history"] = [
		{
			"occurrence": h["occ_date"].isoformat(),
			"status": h["status"],
			"at": utc_iso(h["completed_at"]),
			"by": people.get(h["completed_by"]),
		}
		for h in history
	]
	return item


# --- writing ---------------------------------------------------------------------------------------------


def _schedule(row: dict) -> None:
	"""Reminders for the current occurrence, for everyone concerned; none in the past at scheduling time."""
	nxt = row["next_date"]
	if nxt is None:
		reminders.replace(APP, row["id"], [])
		return
	snoozed = _snoozes([row["id"]]).get((row["id"], nxt))
	due = snoozed or nxt
	hour, minute = (int(x) for x in row["remind_time"].split(":"))
	now = utcnow()
	users = [row["owner_user"], *(s["user"] for s in collab.shares(APP, [row["id"]])[row["id"]])]
	rows = []
	for days in (int(d) for d in row["remind_days"].split(",") if d):
		at = wall_to_utc(
			dt.datetime.combine(due - dt.timedelta(days=days), dt.time(hour, minute)), row["time_zone"]
		)
		if at > now:
			rows += [
				{
					"occurrence": f"{nxt.isoformat()}:{due.isoformat()}",
					"user": u,
					"offset_minutes": days * 1440,
					"due_at": at,
				}
				for u in dict.fromkeys(users)
			]
	reminders.replace(APP, row["id"], rows)


def _announce(row: dict, extra: list[str] | None = None) -> None:
	users = [
		row["owner_user"],
		*(s["user"] for s in collab.shares(APP, [row["id"]])[row["id"]]),
		*(extra or []),
	]
	for u in dict.fromkeys(users):
		frappe.publish_realtime(EVENT, {"item": row["id"]}, user=u, after_commit=True)


def _touch(item_id: str, user: str, **sets) -> dict:
	sets.update(updated=utcnow(), updated_by=user, seq=collab.next_seq(APP))
	frappe.db.sql(
		f"update `{ITEMS}` set {', '.join(f'`{c}` = %s' for c in sets)} where id = %s",
		(*sets.values(), item_id),
	)
	row = _row(item_id)
	_schedule(row)
	translation.refresh(APP, "item", [item_id])
	_announce(row)
	return row


def create(user: str, data: dict) -> dict:
	item_id = data.get("id") or str(uuid.uuid4())
	existing = frappe.db.sql(
		f"select owner_user, deleted from `{ITEMS}` where id = %s", item_id, as_dict=True
	)
	if existing:
		if existing[0]["owner_user"] != user:
			raise ApiError(409, "id_taken", "This id is already used")
		if not existing[0]["deleted"]:
			return get(item_id, user)
	from cloudy_core.docintel import documents, service

	draft = bool(data.get("draft"))
	rep = _repeat(data.get("repeat"))
	anchor = _date(data.get("due"), "due") if (data.get("due") or not draft) else None
	if rep["until"] and anchor and rep["until"] < anchor:
		raise ApiError(
			400, "validation_error", "The repetition must end after the first date", field="repeat.until"
		)
	values = {
		"id": item_id,
		"owner_user": user,
		"title": " ".join((data.get("title") or "").split())[:140] if draft else _title(data.get("title")),
		"notes": ((data.get("notes") or "").strip()[:2000] or None),
		"amount": _amount(data.get("amount")),
		"currency": (data.get("currency") or None) and data["currency"].upper(),
		"anchor": anchor,
		"freq": rep["freq"],
		"interval": rep["interval"],
		"until": rep["until"],
		"remind_days": _remind(data.get("remind_days")),
		"remind_time": data.get("remind_time") or "09:00",
		"time_zone": _zone(data.get("time_zone")),
		"created": utcnow(),
		"updated": utcnow(),
		"updated_by": user,
		"seq": collab.next_seq(APP),
		"deleted": 0,
		"draft": int(draft),
		"document": documents.require_linkable(user, data.get("document")),
		"scan_fp": service.fingerprint_of(user, data.get("scan")),
	}
	values["next_date"] = next_after(values, None)
	frappe.db.sql(f"delete from `{OCCURRENCES}` where item = %s", item_id)  # a restored item starts clean
	frappe.db.sql(
		f"""insert into `{ITEMS}` ({", ".join(f"`{c}`" for c in values)}) values ({", ".join(["%s"] * len(values))})
		on duplicate key update {", ".join(f"`{c}` = values(`{c}`)" for c in values if c not in ("id", "owner_user", "created"))}""",
		tuple(values.values()),
	)
	row = _row(item_id)
	_schedule(row)
	translation.refresh(APP, "item", [item_id])
	_announce(row)
	return get(item_id, user)


def update(user: str, item_id: str, data: dict) -> dict:
	from cloudy_core.docintel import documents

	row, _role = access(item_id, user, "editor", for_update=True)
	sets: dict = {}
	draft = bool(data.get("draft", row["draft"]))
	completing = bool(row["draft"]) and not draft
	if "draft" in data and data["draft"] and not row["draft"]:
		raise ApiError(409, "not_a_draft", "A complete reminder cannot become a draft again")
	if completing:
		sets["draft"] = 0
	if "title" in data:
		sets["title"] = " ".join((data["title"] or "").split())[:140] if draft else _title(data["title"])
	elif completing:
		sets["title"] = _title(row["title"])
	if "document" in data:
		sets["document"] = documents.require_linkable(user, data["document"])
	if "notes" in data:
		sets["notes"] = (data["notes"] or "").strip()[:2000] or None
	if "amount" in data:
		sets["amount"] = _amount(data["amount"])
	if "currency" in data:
		sets["currency"] = data["currency"].upper() if data["currency"] else None
	if "remind_days" in data:
		sets["remind_days"] = _remind(data["remind_days"])
	if "remind_time" in data:
		sets["remind_time"] = data["remind_time"]
	if "time_zone" in data:
		sets["time_zone"] = _zone(data["time_zone"])
	if "due" in data or "repeat" in data or completing:
		merged = dict(row)
		merged["draft"] = int(draft)
		if "due" in data:
			merged["anchor"] = _date(data["due"], "due") if (data["due"] or not draft) else None
		if not draft and merged["anchor"] is None:
			raise ApiError(400, "validation_error", "A due date is required", field="due")
		if "repeat" in data:
			merged.update(_repeat(data["repeat"]))
		last = _last_done([item_id]).get(item_id)
		# The open occurrence follows the new rule, after what was already completed.
		merged["next_date"] = next_after(merged, last["occ_date"] if last else None)
		sets.update({k: merged[k] for k in ("anchor", "freq", "interval", "until", "next_date")})
		frappe.db.sql(f"delete from `{OCCURRENCES}` where item = %s and status = 'open'", item_id)
	if sets:
		_touch(item_id, user, **sets)
	return get(item_id, user)


def complete(user: str, item_id: str, occurrence: str, status: str) -> dict:
	"""Done or paid for the current occurrence; the item moves to its next date. Repeating is harmless."""
	row, _role = access(item_id, user, "editor", for_update=True)
	occ = _date(occurrence, "occurrence")
	done = frappe.db.sql(
		f"select status from `{OCCURRENCES}` where item = %s and occ_date = %s and status in ('done', 'paid')",
		(item_id, occ),
	)
	if done:
		return get(item_id, user)
	if row["next_date"] != occ:
		raise ApiError(409, "not_current", "Only the current occurrence can be completed")
	frappe.db.sql(
		f"""insert into `{OCCURRENCES}` (item, occ_date, status, snoozed_to, completed_at, completed_by)
		values (%s, %s, %s, null, %s, %s) on duplicate key update status = values(status), snoozed_to = null,
		completed_at = values(completed_at), completed_by = values(completed_by)""",
		(item_id, occ, status, utcnow(), user),
	)
	_touch(item_id, user, next_date=next_after(row, occ))
	return get(item_id, user)


def reopen(user: str, item_id: str, occurrence: str) -> dict:
	"""Undo of the latest completion: that occurrence is open again."""
	access(item_id, user, "editor", for_update=True)
	occ = _date(occurrence, "occurrence")
	last = _last_done([item_id]).get(item_id)
	if not last or last["occ_date"] != occ:
		raise ApiError(409, "not_latest", "Only the latest completion can be undone")
	frappe.db.sql(f"delete from `{OCCURRENCES}` where item = %s and occ_date >= %s", (item_id, occ))
	_touch(item_id, user, next_date=occ)
	return get(item_id, user)


def snooze(user: str, item_id: str, occurrence: str, until: str) -> dict:
	"""Moves the current occurrence only; the series keeps its dates."""
	row, _role = access(item_id, user, "editor", for_update=True)
	occ, to = _date(occurrence, "occurrence"), _date(until, "until")
	if row["next_date"] != occ:
		raise ApiError(409, "not_current", "Only the current occurrence can be snoozed")
	if to <= today_in(row["time_zone"]) - dt.timedelta(days=1) or (to - occ).days > 366:
		raise ApiError(400, "validation_error", "Snooze to a date from today", field="until")
	frappe.db.sql(
		f"""insert into `{OCCURRENCES}` (item, occ_date, status, snoozed_to) values (%s, %s, 'open', %s)
		on duplicate key update snoozed_to = values(snoozed_to)""",
		(item_id, occ, None if to == occ else to),
	)
	_touch(item_id, user)
	return get(item_id, user)


def delete(user: str, item_id: str) -> None:
	rows = frappe.db.sql(f"select * from `{ITEMS}` where id = %s for update", item_id, as_dict=True)
	if not rows or rows[0]["deleted"]:
		return
	row = rows[0]
	role = collab.role_of(APP, item_id, row["owner_user"], user)
	if not role:
		raise ApiError(404, "not_found", "No such reminder")
	if role != "owner":
		collab.remove_share(APP, item_id, user)
		_schedule(row)
		return
	people = [s["user"] for s in collab.shares(APP, [item_id])[item_id]]
	frappe.db.sql(
		f"update `{ITEMS}` set deleted = 1, seq = %s, updated = %s where id = %s",
		(collab.next_seq(APP), utcnow(), item_id),
	)
	reminders.clear(APP, item_id)
	for u in dict.fromkeys([row["owner_user"], *people]):
		frappe.publish_realtime(EVENT, {"item": item_id, "deleted": True}, user=u, after_commit=True)


def share(user: str, item_id: str, account_id: str, role: str) -> dict:
	from cloudy_core.notifications import notify

	row, _role = access(item_id, user, "owner", for_update=True)
	if row["draft"]:
		raise ApiError(409, "draft", "Complete the reminder before sharing it")
	target = collab.eligible_user(APP, account_id)
	if collab.set_share(APP, item_id, row["owner_user"], target, role, user):
		_schedule(row)
		_announce(row, [target])
		notify(
			target,
			"tempo.item.shared",
			{
				"owner": collab.persons([user]).get(user, {}).get("name", ""),
				"title": row["title"],
				"due": row["next_date"].isoformat() if row["next_date"] else "",
			},
			link=f"/tempo?item={item_id}",
		)
	return get(item_id, user)


def unshare(user: str, item_id: str, account_id: str) -> None:
	from cloudy_core.identity import accounts

	row, role = access(item_id, user, for_update=True)
	target = accounts.user_of_account(account_id)
	if role != "owner" and target != user:
		raise ApiError(403, "owner_only", "Only the person who created it can remove someone else")
	if collab.remove_share(APP, item_id, target):
		_schedule(row)
		_announce(row, [target])


# --- platform hooks --------------------------------------------------------------------------------------


def reminder_due(r) -> tuple | None:
	rows = frappe.db.sql(f"select * from `{ITEMS}` where id = %s and deleted = 0", r.item, as_dict=True)
	if not rows or not rows[0]["next_date"]:
		return None
	row = rows[0]
	snoozed = _snoozes([row["id"]]).get((row["id"], row["next_date"]))
	due = snoozed or row["next_date"]
	if r.occurrence != f"{row['next_date'].isoformat()}:{due.isoformat()}":
		return None  # completed, snoozed or rescheduled since
	if not collab.role_of(APP, row["id"], row["owner_user"], r.user):
		return None
	params = {
		"title": translation.said(r.user, APP, "item", row["id"], "title", row["title"]),
		"due": due.isoformat(),
		"days": (due - today_in(row["time_zone"])).days,
	}
	if row["amount"] is not None:
		params.update(amount=str(row["amount"]), currency=row["currency"] or "")
	return "tempo.item.reminder", params, f"/tempo?item={row['id']}"


def scan_duplicates(user: str, fingerprint: str | None, document: str | None = None) -> list[dict]:
	"""Core hook `cloudy_scan_duplicates`: reminders this person can see that came from the same document (its
	fingerprint, or the Drive file they link to)."""
	shared = list(collab.shared_with(APP, user))
	who = "(owner_user = %s or id in %s)" if shared else "owner_user = %s"
	rows = frappe.db.sql(
		f"select id, title, next_date, draft from `{ITEMS}` where deleted = 0 and {who} "
		"and (scan_fp = %s or document = %s) order by updated desc limit 5",
		(*((user, tuple(shared)) if shared else (user,)), fingerprint or "-", document or "-"),
		as_dict=True,
	)
	return [
		{
			"app": APP,
			"id": r["id"],
			"title": r["title"],
			"due": r["next_date"].isoformat() if r["next_date"] else None,
			"draft": bool(r["draft"]),
		}
		for r in rows
	]


def footprint() -> dict[str, int]:
	ensure_tables()
	return {APP: int(frappe.db.sql(f"select count(*) from `{ITEMS}` where deleted = 0")[0][0])}


@when_enabled("tempo")
def daily() -> None:
	"""Tombstones older than 30 days go, with their history and shares."""
	ensure_tables()
	cutoff = utcnow() - dt.timedelta(days=30)
	for item_id in frappe.db.sql(
		f"select id from `{ITEMS}` where deleted = 1 and updated < %s", cutoff, pluck=True
	):
		collab.remove_item(APP, item_id)
		frappe.db.sql(f"delete from `{OCCURRENCES}` where item = %s", item_id)
	frappe.db.sql(f"delete from `{ITEMS}` where deleted = 1 and updated < %s", cutoff)


def purge_account(user: str) -> None:
	ensure_tables()
	for item_id in frappe.db.sql(f"select id from `{ITEMS}` where owner_user = %s", user, pluck=True):
		collab.remove_item(APP, item_id)
		reminders.clear(APP, item_id)
		frappe.db.sql(f"delete from `{OCCURRENCES}` where item = %s", item_id)
	frappe.db.sql(f"delete from `{ITEMS}` where owner_user = %s", user)
	frappe.db.sql(f"update `{ITEMS}` set updated_by = null where updated_by = %s", user)
	frappe.db.sql(f"update `{OCCURRENCES}` set completed_by = null where completed_by = %s", user)
	translation.prune(APP)
