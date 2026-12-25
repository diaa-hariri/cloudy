"""Re-evaluation of intelligent albums, started by an administrator (D-217): Administration, Photo Organiser.

New photos and videos are sorted as they arrive (`organize`). What is already in a library is evaluated again only when
an administrator asks for it here: never by an installation, an update, a migration or a restart.

A run lists its items when it starts, so it can be paused, interrupted by a restart and resumed without doing anything
twice. It works in small steps on the background queue, behind uploads, conversions and everything a person waits for,
and stops by itself while the server is busy. It changes results and the pairs the organiser added itself; originals,
albums people made, what they added or removed and their answers about videos stay as they are. An administrator sees
counts, never another person's pictures, names or album titles."""

from __future__ import annotations

import json
import uuid

import frappe
from cloudy_core.api.router import ApiError
from cloudy_core.apps import when_enabled
from frappe.utils import cint, now_datetime

from cloudy_lens import organize, sources

RUNS = "cloudy_lens_recheck"
ITEMS = "cloudy_lens_recheck_item"
SCOPES = ("all", "album", "unclassified", "uncertain")
KINDS = ("photo", "video")
ACTIVE = ("running", "paused")
PHOTO_STEP = 200
LOOKS_AT_ONCE = (
	6  # videos the workers look at at the same time for a run: new ones never wait long behind them
)
STEPS = 5  # per background job, so other jobs of the queue get their turn


def ensure_tables() -> None:
	ascii_id = "character set ascii collate ascii_general_ci"
	frappe.db.sql_ddl(
		f"""create table if not exists `{RUNS}` (
			name char(36) {ascii_id} not null primary key,
			user varchar(140) not null,
			started_by varchar(140) not null,
			scope varchar(16) {ascii_id} not null,
			category varchar(32) {ascii_id} null,
			kind varchar(8) {ascii_id} null,
			recreate tinyint not null default 0,
			state varchar(16) {ascii_id} not null,
			waiting varchar(16) {ascii_id} null,
			total int not null default 0,
			changes text null,
			started datetime(6) not null,
			updated datetime(6) not null,
			finished datetime(6) null,
			key state (state),
			key user (user, started)
		) engine=InnoDB default charset=utf8mb4 collate=utf8mb4_unicode_ci"""
	)
	frappe.db.sql_ddl(
		f"""create table if not exists `{ITEMS}` (
			run char(36) {ascii_id} not null,
			asset varchar(140) {ascii_id} not null,
			kind varchar(8) {ascii_id} not null,
			state varchar(8) {ascii_id} not null default 'waiting',
			primary key (run, asset),
			key next (run, state, kind),
			key asset (asset)
		) engine=InnoDB"""
	)


def forget_assets(assets: list[str]) -> None:
	frappe.db.sql(f"delete from `{ITEMS}` where asset in %s", (tuple(assets),))


def forget_user(user: str) -> None:
	frappe.db.sql(f"delete i from `{ITEMS}` i join `{RUNS}` r on r.name = i.run where r.user = %s", user)
	frappe.db.sql(f"delete from `{RUNS}` where user = %s", user)


# --- choosing items ------------------------------------------------------------------------------------------------


def _account(user: str | None) -> str:
	if not user or not frappe.db.sql(
		f"select 1 from `{organize.STATE}` where user = %s and enabled = 1", user
	):
		raise ApiError(409, "organize_off", "Library organisation is turned off for this account")
	return user


def _select(user: str, scope: str, kind: str | None) -> tuple[str, dict]:
	"""The items of a scope: ready, visible ones, as the organiser itself takes them."""
	where = [organize.VISIBLE, "m.state = 'ready'", "m.meta in ('ready', 'failed')", "a.kind in %(kinds)s"]
	args = {
		"user": user,
		"kinds": (kind,) if kind else KINDS,
		"review": tuple(organize.REVIEW),
		"vague": tuple(organize.GENERIC | organize.REVIEW),
	}
	placed = f"""exists (select 1 from `{organize.PAIRS}` p join `{organize.ALBUMS}` o on o.album = p.album
		join `tabLens Album Item` i on i.album = p.album and i.asset = p.asset
		where p.asset = a.name and o.user = %(user)s and o.gone = 0 and o.cat {{}})"""
	if scope == "unclassified":
		where.append(f"s.label is null and coalesce(s.level, 'unknown') = 'unknown' and not {placed.format('not in %(vague)s')}")  # fmt: skip
	elif scope == "uncertain":
		where.append(f"s.label is null and (s.level = 'probable' or {placed.format('in %(review)s')})")
	return (
		f"""from `tabLens Asset` a join `tabCloudy Media Item` m on m.name = a.`blob`
		left join `{sources.TABLE}` s on s.asset = a.name where {" and ".join(where)}""",
		args,
	)


def _kind_of(category: str) -> str | None:
	if category in ("documents", "memes", "greetings", "nocamera", "similar", "review", "screenshot"):
		return "photo"
	if category.startswith("v_") or category in ("nocamera_v", "short", "screenrec"):
		return "video"
	return None


# --- control -------------------------------------------------------------------------------------------------------


def start(admin: str, b: dict) -> dict:
	user, scope = _account(b.get("user")), b["scope"]
	category, kind = b.get("category"), b.get("kind")
	if scope == "album":
		if category not in organize.TITLES:
			raise ApiError(422, "validation_error", "Choose an album", field="category")
		kind = _kind_of(category) or kind
	else:
		category = None
	run, now = str(uuid.uuid4()), now_datetime()
	if not cint(frappe.db.sql("select get_lock('cloudy-lens-recheck-start', 5)")[0][0]):
		raise ApiError(409, "recheck_running", "A re-evaluation is already open")
	try:
		if frappe.db.sql(f"select 1 from `{RUNS}` where state in %s limit 1", (ACTIVE,)):
			raise ApiError(409, "recheck_running", "A re-evaluation is already open")
		frappe.db.sql(
			f"""insert into `{RUNS}` (name, user, started_by, scope, category, kind, recreate, state, started, updated)
			values (%s, %s, %s, %s, %s, %s, %s, 'running', %s, %s)""",
			(run, user, admin, scope, category, kind, cint(b.get("recreate")), now, now),
		)
		chosen, args = _select(user, scope, kind)
		frappe.db.sql(
			f"insert into `{ITEMS}` (run, asset, kind) select %(run)s, a.name, a.kind {chosen}",
			{**args, "run": run},
		)
		total = cint(frappe.db.sql(f"select count(*) from `{ITEMS}` where run = %s", run)[0][0])
		frappe.db.sql(
			f"update `{RUNS}` set total = %s, state = %s, finished = %s where name = %s",
			(total, "running" if total else "done", None if total else now, run),
		)
		frappe.db.commit()
	finally:
		frappe.db.sql("select release_lock('cloudy-lens-recheck-start')")
	if total:
		_schedule()
	return overview(user)


def control(action: str) -> dict:
	states = {"pause": "paused", "resume": "running", "cancel": "cancelled"}
	if action not in states:
		raise ApiError(404, "not_found", "Not found")
	row = _active(lock=True)
	if not row:
		raise ApiError(409, "recheck_none", "No re-evaluation is open")
	state = states[action]
	now = now_datetime()
	frappe.db.sql(
		f"update `{RUNS}` set state = %s, waiting = null, updated = %s, finished = %s where name = %s",
		(state, now, now if state == "cancelled" else None, row.name),
	)
	if state == "running":
		_schedule()
	return overview(row.user)


def _active(lock: bool = False):
	row = frappe.db.sql(
		f"select * from `{RUNS}` where state in %s order by started limit 1 {'for update' if lock else ''}",
		(ACTIVE,),
		as_dict=True,
	)
	return row[0] if row else None


# --- work ----------------------------------------------------------------------------------------------------------


def _schedule() -> None:
	from cloudy_core import jobs

	jobs.enqueue_once(
		"cloudy_lens.recheck.run",
		job_id="cloudy-lens-recheck",
		queue="long",
		enqueue_after_commit=True,
		timeout=900,
	)


def kick(user: str) -> None:
	"""A video of this account was looked at: the run may go on with it."""
	if frappe.db.sql(f"select 1 from `{RUNS}` where user = %s and state = 'running'", user):
		_schedule()


@when_enabled("lens")
def resume() -> None:
	"""Scheduler (every 3 minutes): goes on with a run somebody started, after a wait or a restart. Starts none."""
	from cloudy_core.storage import workers

	if workers.migrating():
		return
	sources.expire()
	if frappe.db.sql(f"select 1 from `{RUNS}` where state = 'running'"):
		_schedule()


def _busy() -> str | None:
	"""Why the run waits: transfers, photos being prepared, translations people wait for, a loaded server."""
	from cloudy_core.translation import jobs as translation

	return translation.busy()


def run() -> dict:
	"""A few steps of the open run."""
	from cloudy_lens.clip import Unavailable

	if not cint(frappe.db.sql("select get_lock('cloudy-lens-recheck', 0)")[0][0]):
		return {"busy": True}
	try:
		for _ in range(STEPS):
			row = _active()
			if not row or row.state != "running":
				return {"state": row.state if row else None}
			if why := _busy():
				_note(row.name, why)
				return {"waiting": why}
			try:
				went_on = _step(row)
			except Unavailable:  # photos are never judged without smart search
				frappe.db.rollback()
				_note(row.name, "search")
				return {"waiting": "search"}
			frappe.db.commit()
			if not went_on:
				return {"state": "waiting"}  # for the workers: `kick` or the scheduler goes on
		_schedule()
		frappe.db.commit()
		return {"state": "running"}
	finally:
		frappe.db.sql("select release_lock('cloudy-lens-recheck')")


def _note(name: str, waiting: str | None) -> None:
	frappe.db.sql(
		f"update `{RUNS}` set waiting = %s, updated = %s where name = %s", (waiting, now_datetime(), name)
	)
	frappe.db.commit()


def _step(row) -> bool:
	"""One portion; False when only the workers' answers are missing."""
	waiting = lambda kind, n: frappe.db.sql_list(  # noqa: E731
		f"select asset from `{ITEMS}` where run = %s and state = 'waiting' and kind = %s order by asset desc limit %s",
		(row.name, kind, n),
	)
	photos = waiting("photo", PHOTO_STEP)
	if photos:
		_evaluate(row, photos)
		return True
	videos = waiting("video", 500)
	if not videos:
		_finish(row)
		return True
	have = sources.stored(videos)
	ready = [v for v in videos if sources.looked(have.get(v))][:PHOTO_STEP]
	if ready:
		_evaluate(row, ready)
	open_looks = [v for v in videos if v in have and have[v].look_state in ("asked", "reading")]
	new = [v for v in videos if not (v in have and have[v].look_state)][
		: max(0, LOOKS_AT_ONCE - len(open_looks))
	]
	asked = sources.ask(row.user, new)
	if not asked and new:  # no longer there or not readable: nothing to wait for
		_mark(row.name, new, "failed")
		return True
	_note(row.name, None if ready else "workers")
	return bool(ready)


def _evaluate(row, names: list[str]) -> None:
	d, rows = organize.evaluate(row.user, names)
	organize.record(row.user, d, rows)
	only = {row.category} if row.category else None
	changed = organize._apply(
		row.user, d, rows, only=only, rebuild=True, recreate=bool(row.recreate), hold_shared=True
	)
	done = [r["name"] for r in rows]
	_mark(row.name, done, "done")
	_mark(row.name, sorted(set(names) - set(done)), "failed")
	total = json.loads(frappe.db.sql(f"select changes from `{RUNS}` where name = %s", row.name)[0][0] or "{}")
	for part in ("added", "removed"):
		have = total.setdefault(part, {})
		for cat, n in changed[part].items():
			have[cat] = have.get(cat, 0) + n
	total["held"] = total.get("held", 0) + changed["held"]
	frappe.db.sql(
		f"update `{RUNS}` set changes = %s, waiting = null, updated = %s where name = %s",
		(json.dumps(total), now_datetime(), row.name),
	)


def _mark(run_name: str, assets: list[str], state: str) -> None:
	if assets:
		frappe.db.sql(
			f"update `{ITEMS}` set state = %s where run = %s and asset in %s",
			(state, run_name, tuple(assets)),
		)


def _finish(row) -> None:
	now = now_datetime()
	frappe.db.sql(
		f"""update `{RUNS}` set state = 'done', waiting = null, updated = %s, finished = %s
		where name = %s and state = 'running'""",
		(now, now, row.name),
	)


# --- what the administrator sees -----------------------------------------------------------------------------------


def _progress(row) -> dict | None:
	if not row:
		return None
	counts = dict(
		frappe.db.sql(f"select state, count(*) from `{ITEMS}` where run = %s group by state", row.name)
	)
	return {
		"id": row.name,
		"user": row.user,
		"scope": row.scope,
		"category": row.category,
		"kind": row.kind,
		"recreate": bool(row.recreate),
		"state": row.state,
		"waiting": row.waiting,
		"total": cint(row.total),
		"done": cint(counts.get("done")),
		"failed": cint(counts.get("failed")),
		"left": cint(counts.get("waiting")),
		"changes": json.loads(row.changes or "{}"),
		"started": row.started,
		"finished": row.finished,
	}


def accounts() -> list[dict]:
	return frappe.db.sql(
		f"""select s.user as id, coalesce(nullif(u.full_name, ''), s.user) as name from `{organize.STATE}` s
		join `tabUser` u on u.name = s.user where s.enabled = 1 and u.enabled = 1 order by name""",
		as_dict=True,
	)


def overview(user: str | None = None) -> dict:
	people = accounts()
	ids = [p.id for p in people]
	user = user if user in ids else (ids[0] if ids else None)
	active = _active()
	last = frappe.db.sql(
		f"select * from `{RUNS}` where user = %s and state not in %s order by started desc limit 1",
		(user, ACTIVE),
		as_dict=True,
	)
	out = {
		"accounts": people,
		"user": user,
		"run": _progress(active),
		"last": _progress(last[0]) if last else None,
		"albums": [],
		"photos": None,
		"videos": None,
	}
	if not user:
		return out
	have = {
		cat: (gone or not there, cint(n))
		for cat, gone, there, n in frappe.db.sql(
			f"""select o.cat, o.gone, a.name, (select count(*) from `tabLens Album Item` i where i.album = o.album)
			from `{organize.ALBUMS}` o left join `tabLens Album` a on a.name = o.album where o.user = %s""",
			user,
		)
	}
	out["albums"] = [
		{
			"key": cat,
			"kind": _kind_of(cat),
			"state": "none" if cat not in have else "deleted" if have[cat][0] else "there",
			"items": have[cat][1] if cat in have else 0,
		}
		for cat in organize.TITLES
	]
	for kind in KINDS:
		out[f"{kind}s"] = _counts(user, kind)
	return out


def _counts(user: str, kind: str) -> dict:
	chosen, args = _select(user, "all", kind)
	rows = frappe.db.sql(
		f"""select s.origin, s.via, s.level, s.label is not null as answered, s.look_state in ('asked', 'reading') as looking,
			s.look_state = 'failed' as unread, count(*) n, max(s.judged_at) at {chosen} group by 1, 2, 3, 4, 5, 6""",
		args,
		as_dict=True,
	)
	total = lambda test: sum(cint(r.n) for r in rows if test(r))  # noqa: E731
	known = lambda r: r.level is not None  # noqa: E731
	out = {
		"total": total(lambda r: True),
		"evaluated": total(known),
		"levels": {x: total(lambda r, x=x: r.level == x) for x in sources.LEVELS},
		"unclassified": cint(frappe.db.sql(*_count(user, "unclassified", kind))[0][0]),
		"uncertain": cint(frappe.db.sql(*_count(user, "uncertain", kind))[0][0]),
		"last": max((r.at for r in rows if r.at), default=None),
	}
	if kind == "video":
		out["origins"] = {o: total(lambda r, o=o: r.origin == o) for o in sources.ORIGINS}
		out["whatsapp"] = total(lambda r: r.via == "whatsapp")
		out["unknown"] = total(lambda r: known(r) and not r.origin and r.via != "whatsapp")
		out["answered"] = total(lambda r: r.answered)
		out["looking"] = total(lambda r: r.looking)
		out["unread"] = total(lambda r: r.unread)
	return out


def _count(user: str, scope: str, kind: str) -> tuple[str, dict]:
	chosen, args = _select(user, scope, kind)
	return f"select count(*) {chosen}", args
