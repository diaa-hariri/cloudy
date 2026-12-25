"""Agenda: appointments for a person, a couple or a family (D-190).

An appointment has a title, a time (or whole days), an optional place, notes and the people it concerns.
Times are entered as wall-clock times in a time zone and stored as UTC instants with that zone, so an
appointment at 14:00 in Geneva stays at 14:00 in Geneva across clock changes, and someone in another zone
sees the right instant. All-day appointments are dates (first and last day) and cover those days in the
appointment's zone.

The people it concerns are accounts of this server that can use Agenda (Core `collab` shares): they see it
in their agenda, are reminded, and can change it when they are editors. Reminders (Core `reminders`) are
rebuilt on every change: the occurrence key is the start instant, so moving an appointment schedules a new
reminder and never repeats one already sent. A clash for the same person is reported, never refused.
The client chooses the id (UUID), so a retried creation is harmless and deleting then creating the same id
again restores it (Undo).

Smart Scan (D-192): an appointment read from a document can be saved as a draft while its date or title is
missing. A draft has no time slot yet, no reminders, no conflicts and concerns nobody else; it is completed by
giving it a date. `document` links the scanned document in Drive (an id; each viewer's own Drive permission
decides whether it opens) and `scan_fp` remembers which document it came from, so a second scan of the same
document is recognised.

Administrators' view (D-201): an optional server setting, off by default. While it is on, every administrator
(an administrator role, with two-factor authentication when the server requires it) who can use Agenda also sees
every other person's appointments, read-only (`admin_view: true`, role `viewer`, the owner named). It adds no
share: reminders, notifications, conflicts and the people an appointment concerns are unchanged, an administrator
can neither change, delete nor leave such an appointment, and documents still open only with the viewer's own Drive
permission. Drafts stay their creator's. Turning it off restores the usual rules at the next request.
"""

from __future__ import annotations

import datetime as dt
import uuid

import frappe
from cloudy_core import collab, reminders, translation
from cloudy_core.api.router import ApiError
from cloudy_core.apps import when_enabled
from cloudy_core.collab import utc_iso, utcnow
from cloudy_core.timeutil import utc_to_wall, valid_zone, wall_to_utc

APP = "agenda"
EVENTS = "agenda_event"
EVENT = "agenda_changed"
DEFAULT_TIMED = (60,)
ALL_DAY_HOUR = 9  # all-day reminders count back from 09:00 on the first day
MAX_DAYS = 366
MAX_OFFSETS = 5
SETTINGS = "agenda_setting"


def ensure_tables() -> None:
	frappe.db.sql_ddl(
		f"""create table if not exists `{EVENTS}` (
			id char(36) character set ascii not null primary key,
			owner_user varchar(140) not null,
			title varchar(140) not null,
			location varchar(255) null,
			notes varchar(2000) null,
			all_day tinyint not null default 0,
			start_at datetime(6) null,
			end_at datetime(6) null,
			start_date date null,
			end_date date null,
			time_zone varchar(64) character set ascii not null,
			reminders varchar(64) character set ascii not null default '',
			created datetime(6) not null,
			updated datetime(6) not null,
			updated_by varchar(140) null,
			seq bigint unsigned not null,
			deleted tinyint not null default 0,
			draft tinyint not null default 0,
			document varchar(140) null,
			scan_fp char(64) character set ascii null,
			key owner_start (owner_user, deleted, start_at),
			key span (deleted, start_at, end_at),
			key scan (owner_user, scan_fp)
		) engine=InnoDB default charset=utf8mb4 collate=utf8mb4_unicode_ci"""
	)
	columns = set(
		frappe.db.sql(
			"select column_name from information_schema.columns where table_schema = database() and table_name = %s",
			EVENTS,
			pluck=True,
		)
	)
	frappe.db.sql_ddl(
		f"""create table if not exists `{SETTINGS}` (
			name varchar(64) character set ascii not null primary key,
			enabled tinyint not null default 0,
			changed_at datetime(6) null,
			changed_by varchar(140) null
		) engine=InnoDB default charset=utf8mb4 collate=utf8mb4_unicode_ci"""
	)
	if "draft" not in columns:  # tables from before Smart Scan (D-192)
		frappe.db.sql_ddl(
			f"""alter table `{EVENTS}` add column draft tinyint not null default 0,
			add column document varchar(140) null, add column scan_fp char(64) character set ascii null,
			modify start_at datetime(6) null, modify end_at datetime(6) null, add key scan (owner_user, scan_fp)"""
		)


# --- administrators' view (D-201) ------------------------------------------------------------------------


def admin_view_setting() -> dict:
	rows = frappe.db.sql(
		f"select enabled, changed_at, changed_by from `{SETTINGS}` where name = 'admin_view'", as_dict=True
	)
	r = rows[0] if rows else {}
	return {
		"admin_view": bool(r.get("enabled")),
		"changed_at": utc_iso(r["changed_at"]) if r.get("changed_at") else None,
		"changed_by": r.get("changed_by"),
	}


def set_admin_view(actor: str, enabled: bool) -> dict:
	if not isinstance(enabled, bool):
		raise ApiError(400, "validation_error", "Expected true or false", field="admin_view")
	before = admin_view_setting()["admin_view"]
	if before != enabled:
		frappe.db.sql(
			f"""insert into `{SETTINGS}` (name, enabled, changed_at, changed_by) values ('admin_view', %s, %s, %s)
			on duplicate key update enabled = values(enabled), changed_at = values(changed_at), changed_by = values(changed_by)""",
			(int(enabled), utcnow(), actor),
		)
		from cloudy_core import audit

		audit.record(
			"agenda.admin_view_changed", actor=actor, subject="agenda", enabled=enabled, previous=before
		)
	return admin_view_setting()


def observer(user: str) -> bool:
	"""May this person see every appointment, read-only: the setting is on and they are an administrator with the
	administrator's two-factor requirement met (the same test as the administration routes)."""
	from cloudy_core.api.router import admin_needs_two_factor, is_admin

	if not frappe.db.sql(f"select 1 from `{SETTINGS}` where name = 'admin_view' and enabled = 1"):
		return False
	return is_admin(user) and not admin_needs_two_factor(user)


# --- input -----------------------------------------------------------------------------------------------


def _zone(name) -> str:
	try:
		valid_zone(name)
	except ValueError:
		raise ApiError(400, "validation_error", "Unknown time zone", field="time_zone") from None
	return name


def _wall(value, field: str) -> dt.datetime:
	try:
		parsed = dt.datetime.fromisoformat(value)
	except TypeError, ValueError:
		raise ApiError(400, "validation_error", "Expected a local date and time", field=field) from None
	if parsed.tzinfo is not None:
		raise ApiError(400, "validation_error", "Send the wall-clock time and the time zone", field=field)
	return parsed.replace(second=0, microsecond=0)


def _date(value, field: str) -> dt.date:
	try:
		return dt.date.fromisoformat(value)
	except TypeError, ValueError:
		raise ApiError(400, "validation_error", "Expected a date", field=field) from None


def _offsets(value, all_day: bool) -> str:
	if value is None:
		return ",".join(str(m) for m in (() if all_day else DEFAULT_TIMED))
	minutes = sorted({int(m) for m in value})
	if len(minutes) > MAX_OFFSETS or any(m < 0 or m > 60 * 24 * 30 for m in minutes):
		raise ApiError(400, "validation_error", "Reminders are 0 to 30 days before", field="reminders")
	return ",".join(str(m) for m in minutes)


def _span(data: dict, zone: str) -> dict:
	"""Start and end as UTC instants (and dates for all-day appointments) from the client's fields."""
	if data.get("all_day"):
		first = _date(data.get("start_date"), "start_date")
		last = _date(data.get("end_date") or data.get("start_date"), "end_date")
		if last < first or (last - first).days >= MAX_DAYS:
			raise ApiError(400, "validation_error", "The last day must follow the first", field="end_date")
		return {
			"all_day": 1,
			"start_date": first,
			"end_date": last,
			"start_at": wall_to_utc(dt.datetime.combine(first, dt.time()), zone),
			"end_at": wall_to_utc(dt.datetime.combine(last + dt.timedelta(days=1), dt.time()), zone),
		}
	start_at = wall_to_utc(_wall(data.get("start_local"), "start_local"), zone)
	# Without an end, one real hour (not one wall-clock hour, which can be zero or two across a clock change).
	end_at = (
		wall_to_utc(_wall(data["end_local"], "end_local"), zone)
		if data.get("end_local")
		else start_at + dt.timedelta(hours=1)
	)
	if end_at <= start_at or (end_at - start_at).days >= MAX_DAYS:
		raise ApiError(400, "validation_error", "The end must follow the start", field="end_local")
	return {"all_day": 0, "start_date": None, "end_date": None, "start_at": start_at, "end_at": end_at}


def _draft_span(data: dict, zone: str) -> dict:
	"""A draft's time: what was given (checked like any appointment), or none yet."""
	if (data.get("all_day") and data.get("start_date")) or (
		not data.get("all_day") and data.get("start_local")
	):
		return _span(data, zone)
	return {
		"all_day": int(bool(data.get("all_day"))),
		"start_date": None,
		"end_date": None,
		"start_at": None,
		"end_at": None,
	}


# --- reading ---------------------------------------------------------------------------------------------


def _row(event_id: str, for_update: bool = False) -> dict:
	rows = frappe.db.sql(
		f"select * from `{EVENTS}` where id = %s and deleted = 0 {'for update' if for_update else ''}",
		event_id,
		as_dict=True,
	)
	if not rows:
		raise ApiError(404, "not_found", "No such appointment")
	return rows[0]


def access(event_id: str, user: str, need: str = "viewer", for_update: bool = False) -> tuple[dict, str]:
	row = _row(event_id, for_update)
	role = collab.role_of(APP, event_id, row["owner_user"], user)
	if not role and not row["draft"] and observer(user):
		role = "viewer"  # the administrators' view: read-only, never more (D-201)
	if not role:
		raise ApiError(404, "not_found", "No such appointment")
	if need == "editor" and role == "viewer":
		raise ApiError(403, "read_only", "You can see this appointment but not change it")
	if need == "owner" and role != "owner":
		raise ApiError(403, "owner_only", "Only the person who created it can do this")
	return row, role


def view(
	row: dict, role: str, people: dict[str, dict], shared: list[dict], document: dict | None = None
) -> dict:
	zone = row["time_zone"]
	start, end = row["start_at"], row["end_at"]
	return {
		"id": row["id"],
		"title": row["title"],
		"location": row["location"],
		"notes": row["notes"],
		"all_day": bool(row["all_day"]),
		"start_at": utc_iso(start) if start else None,
		"end_at": utc_iso(end) if end else None,
		"start_local": utc_to_wall(start, zone).isoformat(timespec="minutes") if start else None,
		"end_local": utc_to_wall(end, zone).isoformat(timespec="minutes") if end else None,
		"start_date": row["start_date"].isoformat() if row["start_date"] else None,
		"end_date": row["end_date"].isoformat() if row["end_date"] else None,
		"time_zone": zone,
		"reminders": [int(m) for m in row["reminders"].split(",") if m],
		"role": role,
		"owner": people.get(row["owner_user"]),
		"people": [{**people[s["user"]], "role": s["role"]} for s in shared if s["user"] in people],
		"updated_at": utc_iso(row["updated"]),
		"seq": int(row["seq"]),
		"draft": bool(row.get("draft")),
		"document": document,
		# Seen through the administrators' view (D-201), not shared with this person.
		"admin_view": bool(row.get("_observed")),
	}


def _views(rows: list[dict], user: str) -> list[dict]:
	from cloudy_core.docintel import documents

	docs = documents.views(user, [r.get("document") for r in rows])
	ids = [r["id"] for r in rows]
	shared = collab.shares(APP, ids)
	people = collab.persons([r["owner_user"] for r in rows] + [s["user"] for v in shared.values() for s in v])
	out = []
	for r in rows:
		role = (
			"owner"
			if r["owner_user"] == user
			else next((s["role"] for s in shared[r["id"]] if s["user"] == user), None)
		)
		if role is None:  # only through the administrators' view (D-201)
			role, r = "viewer", {**r, "_observed": True}
		out.append(view(r, role, people, shared[r["id"]], docs.get(r.get("document"))))
	return translation.attach(APP, "event", out)


def _visible(
	user: str,
	condition: str,
	values: tuple,
	order: str = "start_at",
	limit: int = 1000,
	everyone: bool = False,
) -> list[dict]:
	"""`everyone`: the administrators' view (D-201), every person's appointments (the caller checked `observer`)."""
	shared = [] if everyone else list(collab.shared_with(APP, user))
	who = "1 = 1" if everyone else "(owner_user = %s or id in %s)" if shared else "owner_user = %s"
	params = () if everyone else (user, tuple(shared)) if shared else (user,)
	return frappe.db.sql(
		f"select * from `{EVENTS}` where deleted = 0 and {who} and {condition} order by {order} limit {int(limit)}",
		params + values,
		as_dict=True,
	)


def between(user: str, start: dt.datetime, end: dt.datetime) -> list[dict]:
	"""Appointments overlapping [start, end) (UTC), for the day, week and month views."""
	if end <= start or (end - start).days > 62:
		raise ApiError(400, "validation_error", "A range of at most 62 days", field="to")
	return _views(
		_visible(user, "draft = 0 and start_at < %s and end_at > %s", (end, start), everyone=observer(user)),
		user,
	)


def upcoming(user: str, limit: int = 50) -> list[dict]:
	return _views(
		_visible(user, "draft = 0 and end_at > %s", (utcnow(),), limit=limit, everyone=observer(user)), user
	)


def drafts(user: str) -> list[dict]:
	"""Appointments saved from a scan before they were complete, newest first (their creator's only)."""
	return _views(
		_visible(user, "draft = 1 and owner_user = %s", (user,), order="updated desc", limit=200), user
	)


def scan_duplicates(user: str, fingerprint: str | None, document: str | None = None) -> list[dict]:
	"""Core hook `cloudy_scan_duplicates`: appointments this person can see that came from the same document (its
	fingerprint, or the Drive file they link to)."""
	rows = _visible(
		user,
		"(scan_fp = %s or document = %s)",
		(fingerprint or "-", document or "-"),
		order="updated desc",
		limit=5,
	)
	return [
		{
			"app": APP,
			"id": r["id"],
			"title": r["title"],
			"start_at": utc_iso(r["start_at"]) if r["start_at"] else None,
			"draft": bool(r["draft"]),
		}
		for r in rows
	]


# --- Smart Scan: appointments created at once (D-195) ------------------------------------------------------

SCAN_IDS = uuid.UUID("6f1d3c52-6a0e-4c43-9b0f-5a7f1f0d9e21")  # namespace of the ids below


def scan_event_id(user: str, fingerprint: str, date: str, start: str | None) -> str:
	"""The same appointment of the same document always gets the same id for the same person: a retried request,
	or the same card scanned again, finds the appointment already made instead of making a second one."""
	return str(uuid.uuid5(SCAN_IDS, f"{user}|{fingerprint}|{date}|{start or ''}"))


def create_from_scan(user: str, body: dict) -> dict:
	"""Creates appointments from one analysis, all or none (one transaction), all linked to the same Drive document.

	Without `reviewed`: the items the analysis found clear (`auto.ready`, or the `items` given among them). With
	`reviewed`: the items the person ticked in Smart Scan's review, each as they corrected it (date, time, title,
	place, notes, people), past ones included as printed. Ids come from the document and the item as read, so a
	retry, a second scan of the same document or a correction made after an Undo never makes a second appointment.
	The concerned person is the account the document names when it can still use Agenda (checked now); people
	chosen in the review are checked like in the form. A name alone never grants access."""
	from cloudy_core.docintel import service

	analysis = service.get(user, body["scan"])
	result = analysis.get("result")
	if analysis["state"] != "ready" or not result:
		raise ApiError(409, "not_ready", "The analysis is not ready")
	appt = result["appointment"]
	auto = appt.get("auto") or {}
	reviewed = body.get("reviewed")
	if reviewed is not None:
		if body.get("items") is not None:
			raise ApiError(400, "validation_error", "Send items or reviewed, not both", field="items")
		indexes = [r["item"] for r in reviewed]
		if len(set(indexes)) != len(indexes) or any(i >= len(appt["items"]) for i in indexes):
			raise ApiError(
				400, "validation_error", "Each reviewed item is one of the analysis's", field="reviewed"
			)
		chosen = [(r["item"], r) for r in reviewed]
	else:
		ready = auto.get("ready") or []
		wanted = body.get("items")
		picked = [i for i in (ready if wanted is None else wanted) if i in ready]
		if wanted is not None and len(picked) != len(wanted):
			raise ApiError(
				400, "validation_error", "Only clear appointments are created at once", field="items"
			)
		chosen = [(i, {}) for i in picked]
	fp = service.fingerprint_of(user, body["scan"]) or body["scan"]
	assignee = auto.get("assignee")
	default_people = []
	if assignee:
		try:
			collab.eligible_user(APP, assignee["id"])
			default_people = [{"id": assignee["id"], "role": "editor"}]
		except ApiError:
			default_people = []  # no longer active or without Agenda: kept for the scanner alone
	title = (appt.get("title") or {}).get("value") or ""
	location = (appt.get("location") or {}).get("value")
	created, existing = [], []
	concerns = None
	for i, fix in chosen:
		it = appt["items"][i]
		read_date, read_start = it["date"]["value"], (it.get("start") or {}).get("value")
		date = fix.get("date") or read_date
		start = fix.get("start") or read_start
		if not date or not start:
			raise ApiError(
				400, "validation_error", "Each appointment needs a day and a time", field="reviewed"
			)
		end = fix["end"] if "end" in fix else (it.get("end") or {}).get("value")
		pro = (it.get("professional") or {}).get("value") or (appt.get("professional") or {}).get("value")
		item_title = (fix.get("title") or title).strip()
		if not item_title:
			raise ApiError(400, "validation_error", "Each appointment needs a title", field="reviewed")
		notes = [
			pro,
			(appt.get("organisation") or {}).get("value"),
			*((appt.get("instructions") or {}).get("value") or []),
		]
		notes = "\n".join(n for n in dict.fromkeys(notes) if n and n != item_title)[:2000] or None
		if "people" in fix:
			people = [{"id": p, "role": "editor"} for p in fix["people"]]
		else:
			people = default_people
		if people and concerns is None:
			concerns = people[0]["id"]
		# The id follows the item as the analysis read it: the same appointment whatever was corrected.
		event_id = scan_event_id(user, fp, read_date or date, read_start or start)
		before = frappe.db.sql(f"select deleted from `{EVENTS}` where id = %s", event_id)
		saved = create(
			user,
			{
				"id": event_id,
				"title": item_title,
				"location": fix["location"]
				if "location" in fix
				else (it.get("location") or {}).get("value") or location,
				"notes": fix["notes"] if "notes" in fix else notes,
				"time_zone": body["time_zone"],
				"start_local": f"{date}T{start}",
				"end_local": f"{date}T{end}" if end and end > start else None,
				"reminders": body.get("reminders"),
				"people": people,
				"document": body.get("document"),
				"scan": body["scan"],
			},
		)
		(existing if before and not before[0][0] else created).append(saved["event"])
	return {"created": created, "existing": existing, "concerns": concerns}


def get(event_id: str, user: str) -> dict:
	row, _role = access(event_id, user)
	return _views([row], user)[0]


def conflicts(
	user: str, start_at: dt.datetime, end_at: dt.datetime, people: list[str], exclude: str | None
) -> list[dict]:
	"""Appointments of the same people at the same time (a gentle warning, never a refusal)."""
	found = {}
	for person in dict.fromkeys([user, *people]):
		for r in _visible(
			person, "draft = 0 and start_at < %s and end_at > %s and all_day = 0", (end_at, start_at)
		):
			if r["id"] != exclude:
				found[r["id"]] = r
	# Only what the asking person may see is described.
	visible = {r["id"] for r in _visible(user, "1 = 1", ())} if found else set()
	views = [
		{
			"id": r["id"],
			"title": r["title"] if r["id"] in visible else None,
			"start_at": utc_iso(r["start_at"]),
			"end_at": utc_iso(r["end_at"]),
		}
		for r in found.values()
	]
	return translation.attach(APP, "event", views)


# --- writing ---------------------------------------------------------------------------------------------


def _people_users(people: list[dict] | None, event_id: str | None = None) -> list[tuple[str, str]]:
	"""New people must be able to use Agenda now; someone the appointment already concerns stays as they are
	(an account that lost Agenda since is not refused, so the appointment can still be edited)."""
	kept: dict[str, str] = {}  # account id -> user, for people already concerned
	if event_id:
		from cloudy_core.identity import accounts

		shared = {s["user"] for s in collab.shares(APP, [event_id])[event_id]}
		for p in people or []:
			try:
				u = accounts.user_of_account(p["id"])
			except ApiError:
				continue
			if u in shared:
				kept[p["id"]] = u
	out = []
	for p in people or []:
		user = kept.get(p["id"]) or collab.eligible_user(APP, p["id"])
		out.append((user, p.get("role") or "viewer"))
	return out


def _sync_people(
	event_id: str, owner: str, wanted: list[tuple[str, str]], actor: str, title: str, start: str
) -> list[str]:
	"""Make the shares match; returns the people newly added (they are told)."""
	from cloudy_core.notifications import notify

	current = {s["user"]: s["role"] for s in collab.shares(APP, [event_id])[event_id]}
	wanted_map = {u: r for u, r in wanted if u != owner}
	# Clients only see active accounts: a deactivated person's share is left as it is, never removed unseen.
	visible = collab.persons(list(current))
	for u in current:
		if u not in wanted_map and u in visible:
			collab.remove_share(APP, event_id, u)
	added = []
	for u, r in wanted_map.items():
		if collab.set_share(APP, event_id, owner, u, r, actor) and u not in current:
			added.append(u)
	owner_name = collab.persons([actor]).get(actor, {}).get("name", "")
	for u in added:
		if u != actor:
			notify(
				u,
				"agenda.event.shared",
				{"owner": owner_name, "title": title, "start": start},
				link=f"/agenda?event={event_id}",
			)
	return added


def _schedule(row: dict) -> None:
	"""Reminders for everyone concerned, rebuilt from the stored appointment (none for a draft)."""
	if row.get("draft") or row["start_at"] is None:
		reminders.clear(APP, row["id"])
		return
	offsets = [int(m) for m in row["reminders"].split(",") if m]
	users = [row["owner_user"], *(s["user"] for s in collab.shares(APP, [row["id"]])[row["id"]])]
	if row["all_day"]:
		base = wall_to_utc(dt.datetime.combine(row["start_date"], dt.time(ALL_DAY_HOUR)), row["time_zone"])
		expires = row["end_at"]
	else:
		base, expires = row["start_at"], row["start_at"]
	key = row["start_at"].strftime("%Y%m%dT%H%M%S")
	if expires is not None and expires <= collab.utcnow():
		offsets = []  # an appointment already past (a scanned card kept for the record): nothing to remind
	reminders.replace(
		APP,
		row["id"],
		[
			{
				"occurrence": key,
				"user": u,
				"offset_minutes": m,
				"due_at": base - dt.timedelta(minutes=m),
				"expires_at": expires,
			}
			for u in dict.fromkeys(users)
			for m in offsets
		],
	)


def _announce(row: dict, extra: list[str] | None = None) -> None:
	users = [
		row["owner_user"],
		*(s["user"] for s in collab.shares(APP, [row["id"]])[row["id"]]),
		*(extra or []),
	]
	for u in dict.fromkeys(users):
		frappe.publish_realtime(
			EVENT, {"event": row["id"], "seq": int(row["seq"])}, user=u, after_commit=True
		)


def create(user: str, data: dict) -> dict:
	event_id = data.get("id") or str(uuid.uuid4())
	existing = frappe.db.sql(
		f"select owner_user, deleted from `{EVENTS}` where id = %s", event_id, as_dict=True
	)
	if existing:
		if existing[0]["owner_user"] != user:
			raise ApiError(409, "id_taken", "This id is already used")
		if not existing[0]["deleted"]:
			return {"event": get(event_id, user), "conflicts": []}  # a retried creation
	from cloudy_core.docintel import documents, service

	zone = _zone(data.get("time_zone"))
	draft = bool(data.get("draft"))
	if draft and data.get("people"):
		raise ApiError(
			400, "validation_error", "People are added when the draft is completed", field="people"
		)
	span = _draft_span(data, zone) if draft else _span(data, zone)
	people = _people_users(data.get("people"))
	title = " ".join((data.get("title") or "").split())[:140] if draft else _title(data.get("title"))
	document = documents.require_linkable(user, data.get("document"))
	scan_fp = service.fingerprint_of(user, data.get("scan"))
	now, seq = utcnow(), collab.next_seq(APP)
	values = {
		"id": event_id,
		"owner_user": user,
		"title": title,
		"location": _text(data.get("location"), 255),
		"notes": _text(data.get("notes"), 2000),
		"time_zone": zone,
		"reminders": _offsets(data.get("reminders"), bool(span["all_day"])),
		"created": now,
		"updated": now,
		"updated_by": user,
		"seq": seq,
		"deleted": 0,
		"draft": int(draft),
		"document": document,
		"scan_fp": scan_fp,
		**span,
	}
	columns = ", ".join(values)
	frappe.db.sql(
		f"""insert into `{EVENTS}` ({columns}) values ({", ".join(["%s"] * len(values))})
		on duplicate key update {", ".join(f"{c} = values({c})" for c in values if c not in ("id", "owner_user", "created"))}""",
		tuple(values.values()),
	)
	row = _row(event_id)
	if not draft:
		_sync_people(event_id, user, people, user, title, utc_iso(row["start_at"]))
	_schedule(row)
	translation.refresh(APP, "event", [event_id])
	_announce(row)
	found = (
		conflicts(user, row["start_at"], row["end_at"], [u for u, _r in people], event_id)
		if not row["all_day"] and not draft
		else []
	)
	return {"event": get(event_id, user), "conflicts": found}


def _title(value) -> str:
	title = " ".join((value or "").split())
	if not title:
		raise ApiError(400, "validation_error", "A title is required", field="title")
	return title[:140]


def _text(value, limit: int) -> str | None:
	value = (value or "").strip()
	return value[:limit] or None


def update(user: str, event_id: str, data: dict) -> dict:
	from cloudy_core.docintel import documents

	row, role = access(event_id, user, "editor", for_update=True)
	sets: dict = {}
	draft = bool(data.get("draft", row["draft"]))
	if "draft" in data and bool(data["draft"]) != bool(row["draft"]):
		if data["draft"]:
			raise ApiError(409, "not_a_draft", "A complete appointment cannot become a draft again")
		sets["draft"] = 0
	if "title" in data:
		sets["title"] = " ".join((data["title"] or "").split())[:140] if draft else _title(data["title"])
	elif not draft and row["draft"]:
		sets["title"] = _title(row["title"])  # completing needs a title
	if "document" in data:
		sets["document"] = documents.require_linkable(user, data["document"])
	for field, limit in (("location", 255), ("notes", 2000)):
		if field in data:
			sets[field] = _text(data[field], limit)
	zone = _zone(data["time_zone"]) if "time_zone" in data else row["time_zone"]
	timing = {"all_day", "start_local", "end_local", "start_date", "end_date", "time_zone"}
	if timing & set(data) or (row["draft"] and not draft):
		start, end = row["start_at"], row["end_at"]
		merged = {
			"all_day": data.get("all_day", bool(row["all_day"])),
			"start_local": data.get("start_local")
			or (start and utc_to_wall(start, row["time_zone"]).isoformat()),
			"end_local": data.get("end_local") or (end and utc_to_wall(end, row["time_zone"]).isoformat()),
			"start_date": data.get("start_date") or (row["start_date"] and row["start_date"].isoformat()),
			"end_date": data.get("end_date") or (row["end_date"] and row["end_date"].isoformat()),
		}
		if "start_local" in data and "end_local" not in data and not merged["all_day"]:
			# Moving the start keeps the duration ("+1 h"); a draft without a time gets the usual hour.
			merged["end_local"] = (
				(_wall(data["start_local"], "start_local") + (end - start)).isoformat() if start else None
			)
		sets.update(_draft_span(merged, zone) if draft else _span(merged, zone), time_zone=zone)
	if "reminders" in data:
		sets["reminders"] = _offsets(data["reminders"], bool(sets.get("all_day", row["all_day"])))
	if "people" in data and role != "owner":
		raise ApiError(403, "owner_only", "Only the person who created it can change who it concerns")
	if draft and data.get("people"):
		raise ApiError(
			400, "validation_error", "People are added when the draft is completed", field="people"
		)
	people = _people_users(data["people"], event_id) if "people" in data else None
	if sets:
		sets.update(updated=utcnow(), updated_by=user, seq=collab.next_seq(APP))
		frappe.db.sql(
			f"update `{EVENTS}` set {', '.join(f'{c} = %s' for c in sets)} where id = %s",
			(*sets.values(), event_id),
		)
	before = [s["user"] for s in collab.shares(APP, [event_id])[event_id]]
	row = _row(event_id)
	if people is not None and not draft:
		_sync_people(event_id, row["owner_user"], people, user, row["title"], utc_iso(row["start_at"]))
	_schedule(row)
	translation.refresh(APP, "event", [event_id])
	_announce(row, before)
	found = (
		conflicts(
			user,
			row["start_at"],
			row["end_at"],
			[s["user"] for s in collab.shares(APP, [event_id])[event_id]],
			event_id,
		)
		if not row["all_day"] and not draft
		else []
	)
	return {"event": get(event_id, user), "conflicts": found}


def delete(user: str, event_id: str) -> None:
	"""The creator deletes it for everyone; someone it concerns removes it from their own agenda."""
	rows = frappe.db.sql(f"select * from `{EVENTS}` where id = %s for update", event_id, as_dict=True)
	if not rows or rows[0]["deleted"]:
		return
	row = rows[0]
	role = collab.role_of(APP, event_id, row["owner_user"], user)
	if not role and not row["draft"] and observer(user):
		# The administrators' view is read-only: nothing to delete or leave (D-201).
		raise ApiError(403, "read_only", "You can see this appointment but not change it")
	if not role:
		raise ApiError(404, "not_found", "No such appointment")
	if role != "owner":
		collab.remove_share(APP, event_id, user)
		_schedule(row)
		frappe.publish_realtime(EVENT, {"event": event_id, "removed": True}, user=user, after_commit=True)
		return
	people = [s["user"] for s in collab.shares(APP, [event_id])[event_id]]
	seq = collab.next_seq(APP)
	frappe.db.sql(
		f"update `{EVENTS}` set deleted = 1, seq = %s, updated = %s where id = %s", (seq, utcnow(), event_id)
	)
	reminders.clear(APP, event_id)
	# Shares stay with the tombstone so that Undo (creating the same id again) restores them.
	for u in dict.fromkeys([row["owner_user"], *people]):
		frappe.publish_realtime(EVENT, {"event": event_id, "deleted": True}, user=u, after_commit=True)


# --- platform hooks --------------------------------------------------------------------------------------


def reminder_due(r) -> tuple | None:
	"""Core reminders: what to say, or None when the appointment is gone, moved or no longer theirs."""
	rows = frappe.db.sql(f"select * from `{EVENTS}` where id = %s and deleted = 0", r.item, as_dict=True)
	if (
		not rows
		or rows[0]["start_at"] is None
		or rows[0]["start_at"].strftime("%Y%m%dT%H%M%S") != r.occurrence
	):
		return None
	row = rows[0]
	if not collab.role_of(APP, row["id"], row["owner_user"], r.user):
		return None
	params = {
		"title": translation.said(r.user, APP, "event", row["id"], "title", row["title"]),
		"start": utc_iso(row["start_at"]),
		"zone": row["time_zone"],
		"all_day": bool(row["all_day"]),
	}
	if row["location"]:
		params["location"] = row["location"]
	return "agenda.event.reminder", params, f"/agenda?event={row['id']}"


def footprint() -> dict[str, int]:
	ensure_tables()
	return {APP: int(frappe.db.sql(f"select count(*) from `{EVENTS}` where deleted = 0")[0][0])}


@when_enabled("agenda")
def daily() -> None:
	"""Tombstones older than 30 days go (with their shares)."""
	ensure_tables()
	cutoff = utcnow() - dt.timedelta(days=30)
	for event_id in frappe.db.sql(
		f"select id from `{EVENTS}` where deleted = 1 and updated < %s", cutoff, pluck=True
	):
		collab.remove_item(APP, event_id)
	frappe.db.sql(f"delete from `{EVENTS}` where deleted = 1 and updated < %s", cutoff)


def purge_account(user: str) -> None:
	"""Account deletion: the appointments the person created, with their shares and reminders."""
	ensure_tables()
	for event_id in frappe.db.sql(f"select id from `{EVENTS}` where owner_user = %s", user, pluck=True):
		collab.remove_item(APP, event_id)
		reminders.clear(APP, event_id)
	frappe.db.sql(f"delete from `{EVENTS}` where owner_user = %s", user)
	frappe.db.sql(f"update `{EVENTS}` set updated_by = null where updated_by = %s", user)
	translation.prune(APP)
