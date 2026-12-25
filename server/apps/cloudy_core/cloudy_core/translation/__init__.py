"""Intelligent translation of what people write in Flow, Basket, Agenda and Tempo (D-216).

The record keeps what its author wrote: it is the only original and nothing here ever changes it. Next to it, one row
of `cloudy_translation` per translated field holds the detected language and the text in the other languages, tied to
the original by its SHA-256. A translation is only ever shown for the exact text it was made from.

- What can be translated is a closed list (`ALLOWED`). Each app describes its records with a `Source`
  (hook `cloudy_translation_sources`); a kind or field outside the list is refused, so nothing of Lens, Drive or any
  later app is read by accident.
- An app calls `refresh()` in the transaction that writes a record. Unchanged text does nothing; new text replaces the
  row and waits for the worker. `sweep()` finds what was written before translation was on, a little at a time.
- The worker (tools/translate) leases rows, new text before old, and reports. A report for text that changed
  meanwhile is dropped. An accepted one gives the record a new change number, so open apps show it by themselves.
- Everything runs on this server. Logs and errors never hold the text.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field

import frappe
from frappe.utils import cint

from cloudy_core.collab import utc_iso, utcnow

TABLE = "cloudy_translation"
LANGS = ("en", "fr", "ar")

# app -> kind -> fields. Lens and Drive are left out on purpose (owner's decision, D-216).
ALLOWED: dict[str, dict[str, tuple[str, ...]]] = {
	"flow": {
		"task": ("title", "note"),
		"project": ("name",),
		"sprint": ("name",),
		"status": ("name",),
		"message": ("text",),
	},
	"basket": {"list": ("name",), "item": ("name", "note")},
	"agenda": {"event": ("title", "notes")},
	"tempo": {"item": ("title", "notes")},
}

MAX_ATTEMPTS = 3
MAX_CHARS = 6000  # longer texts stay as written
LEASE_MINUTES = 60  # a long note takes minutes; a restarted worker frees its leases at once
NEW, OLD = 0, 1  # priorities: what somebody just wrote, then what was there before

SETTINGS_KEY = "cloudy_translation_settings"
DEFAULTS = {
	"enabled": False,  # an installation starts without it: the model is a separate download
	"paused": False,  # nothing is translated for now; what exists stays visible
	"history": True,  # also translate what was written before
	"everyone": True,  # accounts that never chose take part
	"threads": 3,
	"idle_unload": 300,
	"daily": 0,  # texts per day at most, for a server open to strangers; 0: no limit
}
LIMITS = {"threads": (1, 16), "idle_unload": (30, 3600), "daily": (0, 100000)}


@dataclass(frozen=True)
class Source:
	"""How Core reads one kind of record. `columns` maps the field's API name to its column. `visible` is SQL that is
	true when a record is seen by one of `%(users)s`; `live` when it still exists."""

	app: str
	kind: str
	table: str
	columns: dict[str, str]
	visible: str
	announce: Callable[[str], None]  # new change number, and tell those who see it
	access: Callable[[str, str, str], None]  # (id, user, "viewer" | "editor"): raises like the app does
	live: str = "s.deleted = 0"
	writer: str = "s.owner_user"  # SQL: whose words they are
	created: str | None = "s.created"  # newest first; without one, in any order
	hints: dict[str, str] = field(default_factory=dict)  # field -> what the text is, for the model


# --- table and settings ----------------------------------------------------------------------------------


def ensure_table() -> None:
	frappe.db.sql_ddl(
		f"""create table if not exists `{TABLE}` (
			id bigint unsigned not null auto_increment primary key,
			app varchar(16) character set ascii not null,
			kind varchar(16) character set ascii not null,
			item char(36) character set ascii not null,
			field varchar(16) character set ascii not null,
			hash char(64) character set ascii not null,
			state varchar(10) character set ascii not null default 'pending',
			lang varchar(8) character set ascii null,
			en text null,
			fr text null,
			ar text null,
			manual varchar(16) character set ascii not null default '',
			doubtful varchar(16) character set ascii not null default '',
			priority tinyint unsigned not null default 0,
			attempts tinyint unsigned not null default 0,
			lease varchar(36) character set ascii null,
			leased_until datetime(6) null,
			error varchar(80) character set ascii null,
			model varchar(80) character set ascii null,
			ms int unsigned null,
			created datetime(6) not null,
			updated datetime(6) not null,
			unique key field_of (app, kind, item, field),
			key queue (state, priority, updated),
			key same (hash, app, kind, field)
		) engine=InnoDB default charset=utf8mb4 collate=utf8mb4_unicode_ci"""
	)


def settings() -> dict:
	raw = frappe.db.get_global(SETTINGS_KEY)
	stored = json.loads(raw) if raw else {}
	return {**DEFAULTS, **{k: v for k, v in stored.items() if k in DEFAULTS}}


def save_settings(changes: dict) -> dict:
	from cloudy_core.api.router import ApiError

	current = settings()
	for key, value in changes.items():
		if key not in DEFAULTS:
			continue
		if isinstance(DEFAULTS[key], bool):
			current[key] = bool(value)
			continue
		low, high = LIMITS[key]
		if not low <= int(value) <= high:
			raise ApiError(400, "validation_error", f"Between {low} and {high}", field=key)
		current[key] = int(value)
	frappe.db.set_global(SETTINGS_KEY, json.dumps(current))
	return current


def enabled() -> bool:
	return settings()["enabled"]


def participants() -> list[str]:
	"""The accounts for whom texts are translated. A record is translated when one of them sees it."""
	default = 1 if settings()["everyone"] else 0
	return frappe.db.sql(
		"""select a.user from `tabCloudy Account` a join `tabUser` u on u.name = a.user
		where u.enabled = 1 and coalesce(nullif(a.translate, ''), if(%s, 'on', 'off')) = 'on'""",
		default,
		pluck=True,
	)


def participates(user: str) -> bool:
	choice = frappe.db.get_value("Cloudy Account", {"user": user}, "translate")
	return choice == "on" if choice else settings()["everyone"]


# --- sources ---------------------------------------------------------------------------------------------


def sources() -> dict[tuple[str, str], Source]:
	"""The apps' records, checked against the closed list. Apps that are off are left out."""
	from cloudy_core.apps import enabled as app_enabled

	out = {}
	for path in frappe.get_hooks("cloudy_translation_sources"):
		for source in frappe.get_attr(path):
			permitted = ALLOWED.get(source.app, {}).get(source.kind)
			if permitted is None or not set(source.columns) <= set(permitted):
				raise ValueError(f"{source.app}.{source.kind} is not on the translation list")
			if app_enabled(source.app):
				out[(source.app, source.kind)] = source
	return out


def digest(text: str) -> str:
	return hashlib.sha256(text.encode()).hexdigest()


_URL = re.compile(r"(?:https?://|www\.)\S+|\S+@\S+\.\S+", re.IGNORECASE)


def worth(text: str) -> bool:
	"""Numbers, links, codes and emojis alone have nothing to translate."""
	letters = [c for c in _URL.sub(" ", text) if c.isalpha()]
	return len(letters) >= 2 and len(text) <= MAX_CHARS


# --- queue -----------------------------------------------------------------------------------------------


def refresh(app: str, kind: str, ids: Iterable[str]) -> None:
	"""Called by an app after writing records, in the same transaction."""
	ids = tuple(dict.fromkeys(ids))
	if not ids:
		return
	source = sources().get((app, kind))
	users = participants() if source and enabled() else []
	if users:
		_queue(source, users, NEW, "s.id in %(ids)s", {"ids": ids}, limit=len(ids))
	if source:  # also while translation is off: nothing made from an earlier text is kept
		frappe.db.sql(
			f"""delete t from `{TABLE}` t join `{source.table}` s on s.id = t.item
			where t.app = %s and t.kind = %s and t.item in %s and not ({_current(source, "t", "s")})""",
			(app, kind, ids),
		)


def _current(source: Source, row: str, record: str) -> str:
	"""SQL: the translation row was made from what the record says now."""
	return " or ".join(
		f"({row}.field = '{name}' and {row}.hash = convert(sha2(coalesce({record}.`{column}`, ''), 256) using ascii))"
		for name, column in source.columns.items()
	)


def _queue(source: Source, users: list[str], priority: int, where: str, values: dict, limit: int) -> int:
	columns = ", ".join(f"s.`{column}` as `f_{name}`" for name, column in source.columns.items())
	rows = frappe.db.sql(
		f"""select s.id, {source.writer} as writer, {columns} from `{source.table}` s
		where {where} and ({source.live}) and ({source.visible}) order by {source.created or "s.id"} desc limit %(limit)s""",
		{**values, "users": tuple(users), "limit": limit},
		as_dict=True,
	)
	if not rows:
		return 0
	known = {
		(r[0], r[1]): r[2]
		for r in frappe.db.sql(
			f"select item, field, hash from `{TABLE}` where app = %s and kind = %s and item in %s",
			(source.app, source.kind, tuple(r["id"] for r in rows)),
		)
	}
	count = 0
	for row in rows:
		for name in source.columns:
			text = row[f"f_{name}"]
			had = known.get((row["id"], name))
			if not text:
				if had:
					frappe.db.sql(
						f"delete from `{TABLE}` where app = %s and kind = %s and item = %s and field = %s",
						(source.app, source.kind, row["id"], name),
					)
				continue
			if had != digest(text):
				_put(
					source,
					row["id"],
					name,
					text,
					priority,
					row["writer"] if priority == OLD else frappe.session.user,
				)
				count += 1
	return count


def _put(source: Source, item: str, name: str, text: str, priority: int, writer: str | None) -> None:
	"""The row for a new text. The same words translated before for the same purpose are used again, but only from
	records the writer sees: a translation that is there at once must not tell that somebody else wrote the same."""
	now, mark = utcnow(), digest(text)
	values = {
		"state": "pending",
		"lang": None,
		"en": None,
		"fr": None,
		"ar": None,
		"model": None,
		"doubtful": "",
	}
	if not worth(text):
		values["state"] = "skipped"
	else:
		same = _same(source, name, [mark], writer)
		if same:
			values.update({k: v for k, v in same[0].items() if k != "hash"}, state="done")
	frappe.db.sql(
		f"""insert into `{TABLE}` (app, kind, item, field, hash, state, lang, en, fr, ar, model, doubtful, priority,
			created, updated)
		values (%(app)s, %(kind)s, %(item)s, %(field)s, %(hash)s, %(state)s, %(lang)s, %(en)s, %(fr)s, %(ar)s,
			%(model)s, %(doubtful)s, %(priority)s, %(now)s, %(now)s)
		on duplicate key update hash = values(hash), state = values(state), lang = values(lang), en = values(en),
			fr = values(fr), ar = values(ar), model = values(model), doubtful = values(doubtful), manual = '',
			priority = values(priority), attempts = 0, lease = null, leased_until = null, error = null, ms = null,
			updated = values(updated)""",
		{
			**values,
			"app": source.app,
			"kind": source.kind,
			"item": item,
			"field": name,
			"hash": mark,
			"priority": priority,
			"now": now,
		},
	)


def _same(source: Source, name: str, marks: list[str], user: str | None) -> list[dict]:
	"""Finished translations of the same words, from records `user` sees; from none without a user."""
	return frappe.db.sql(
		f"""select t.hash, t.lang, t.en, t.fr, t.ar, t.model, t.doubtful from `{TABLE}` t
		join `{source.table}` s on s.id = t.item
		where t.hash in %(marks)s and t.app = %(app)s and t.kind = %(kind)s and t.field = %(field)s
		and t.state = 'done' and t.manual = '' and ({source.visible}) group by t.hash""",
		{
			"marks": tuple(marks),
			"app": source.app,
			"kind": source.kind,
			"field": name,
			"users": (user or "",),
		},
		as_dict=True,
	)


SWEEP = 200  # records of one kind looked at in one run


def sweep(limit: int = SWEEP) -> int:
	"""Scheduler: queues texts without a translation row (written before, by another path, or newly shared), newest
	first and a few at a time, and removes the rows of records that no longer exist."""
	prune()  # also when it is off: deleted words never stay behind
	s = settings()
	if not s["enabled"]:
		return 0
	users = participants()
	if s["paused"] or not users:
		return 0
	count = 0
	for source in sources().values():
		missing = " or ".join(
			f"""(s.`{column}` is not null and s.`{column}` != '' and not exists (select 1 from `{TABLE}` t
				where t.app = '{source.app}' and t.kind = '{source.kind}' and t.item = s.id and t.field = '{name}'
				and t.hash = convert(sha2(s.`{column}`, 256) using ascii)))"""
			for name, column in source.columns.items()
		)
		recent = s["history"] or not source.created
		since = "1 = 1" if recent else f"{source.created} > utc_timestamp() - interval 1 day"
		count += _queue(source, users, OLD, f"({missing}) and {since}", {}, limit)
	return count


def prune(app: str | None = None) -> None:
	"""A record gone from its app takes its translations along."""
	for path in frappe.get_hooks("cloudy_translation_sources"):
		for source in frappe.get_attr(path):
			if app in (None, source.app):
				frappe.db.sql(
					f"""delete t from `{TABLE}` t left join `{source.table}` s on s.id = t.item
					where t.app = %s and t.kind = %s and s.id is null""",
					(source.app, source.kind),
				)


def requeue_failed() -> int:
	frappe.db.sql(
		f"""update `{TABLE}` set state = 'pending', attempts = 0, error = null, priority = %s
		where state = 'failed'""",
		OLD,
	)
	return cint(frappe.db.sql("select row_count()")[0][0])


# --- what clients read -----------------------------------------------------------------------------------


def attach(app: str, kind: str, views: list[dict]) -> list[dict]:
	"""Adds `i18n` to the views of records: {field: {lang, state, text: {language: text}}}. Older apps ignore it."""
	fields = ALLOWED[app][kind]
	ids = tuple(v["id"] for v in views if v.get("id") and any(v.get(f) for f in fields))
	if not ids or not enabled():
		return views
	found: dict[str, dict[str, dict]] = {}
	for row in frappe.db.sql(
		f"""select item, field, hash, state, lang, en, fr, ar, manual, doubtful from `{TABLE}`
		where app = %s and kind = %s and item in %s and state != 'skipped'""",
		(app, kind, ids),
		as_dict=True,
	):
		found.setdefault(row["item"], {})[row["field"]] = row
	for v in views:
		shown = {
			name: _shown(row)
			for name, row in found.get(v.get("id"), {}).items()
			if v.get(name) and row["hash"] == digest(v[name])  # never the translation of an earlier text
		}
		if shown:
			v["i18n"] = shown
	return views


def _shown(row: dict) -> dict:
	out: dict = {
		"state": "pending" if row["state"] == "processing" else row["state"],
		"lang": row["lang"],
		"text": {},
	}
	if row["state"] == "done":
		doubtful = row["doubtful"].split(",")
		out["text"] = {t: row[t] for t in LANGS if row[t] and t != row["lang"] and t not in doubtful}
		if row["manual"]:
			out["manual"] = row["manual"].split(",")
	return out


def of_texts(user: str, app: str, kind: str, name: str, texts: list[str]) -> list[dict | None]:
	"""Translations by the words themselves, for copies of a text that are not records (suggestions, past sprints),
	from records this person sees."""
	source = sources().get((app, kind)) if texts and enabled() else None
	if not source:
		return [None] * len(texts)
	marks = [digest(t or "") for t in texts]
	found = _same(source, name, marks, user)
	by_mark = {r["hash"]: _shown({**r, "state": "done", "manual": ""}) for r in found}
	return [by_mark.get(m) for m in marks]


def said(user: str, app: str, kind: str, item: str, name: str, text: str) -> str:
	"""A record's text in the language of one person's account, for their notifications; the original otherwise."""
	if not text or not enabled() or not participates(user):
		return text
	lang = (frappe.db.get_value("User", user, "language") or "")[:2]
	if lang not in LANGS:
		return text
	view = attach(app, kind, [{"id": item, name: text}])[0]
	return view.get("i18n", {}).get(name, {}).get("text", {}).get(lang) or text


def matching(app: str, kind: str, like: str) -> tuple[str, list[str]]:
	"""SQL and its values for an app's own search over its table: a translation the person would be shown contains
	`like`. The same rules as `attach`: translation is on, the text is the current one, the wording is reliable."""
	source = sources().get((app, kind)) if enabled() else None
	if not source:
		return "0 = 1", []
	said = " or ".join(f"(t.{lang} like %s and not find_in_set('{lang}', t.doubtful))" for lang in LANGS)
	return (
		f"""exists (select 1 from `{TABLE}` t where t.app = '{app}' and t.kind = '{kind}' and t.item = `{source.table}`.id
			and t.state = 'done' and ({_current(source, "t", f"`{source.table}`")}) and ({said}))""",
		[like] * len(LANGS),
	)


# --- by hand ---------------------------------------------------------------------------------------------


def _editable(user: str, app: str, kind: str, item: str, name: str) -> tuple[Source, dict]:
	from cloudy_core.api.router import ApiError

	source = sources().get((app, kind))
	if not source or name not in source.columns or not enabled():
		raise ApiError(404, "not_found", "Nothing to translate here")
	source.access(item, user, "editor")
	rows = frappe.db.sql(
		f"""select t.*, s.`{source.columns[name]}` as source from `{TABLE}` t join `{source.table}` s on s.id = t.item
		where t.app = %s and t.kind = %s and t.item = %s and t.field = %s for update""",
		(app, kind, item, name),
		as_dict=True,
	)
	if not rows or rows[0]["hash"] != digest(rows[0]["source"] or ""):
		raise ApiError(404, "not_found", "Nothing to translate here")
	return source, rows[0]


def correct(user: str, app: str, kind: str, item: str, name: str, lang: str, text: str) -> dict:
	"""A person's own wording for one language. It is kept until the original changes; the original is not touched."""
	from cloudy_core.api.router import ApiError

	source, row = _editable(user, app, kind, item, name)
	if row["state"] != "done" or lang == row["lang"]:
		raise ApiError(409, "not_translated", "There is no translation to correct yet")
	text = text.strip()
	if not text:
		raise ApiError(400, "validation_error", "Some text is required", field="text")
	manual = ",".join(t for t in LANGS if t == lang or t in row["manual"].split(","))
	doubtful = ",".join(t for t in row["doubtful"].split(",") if t and t != lang)
	frappe.db.sql(
		f"update `{TABLE}` set `{lang}` = %s, manual = %s, doubtful = %s, updated = %s where id = %s",
		(text, manual, doubtful, utcnow(), row["id"]),
	)
	source.announce(item)
	return _shown({**row, lang: text, "manual": manual, "doubtful": doubtful})


def again(user: str, app: str, kind: str, item: str, name: str) -> dict:
	"""Translate one text once more; corrections made by hand are replaced."""
	source, row = _editable(user, app, kind, item, name)
	if row["state"] in ("done", "failed"):
		frappe.db.sql(
			f"""update `{TABLE}` set state = 'pending', en = null, fr = null, ar = null, manual = '', doubtful = '',
			attempts = 0, error = null, priority = %s, updated = %s where id = %s""",
			(NEW, utcnow(), row["id"]),
		)
		source.announce(item)
		row["state"] = "pending"
	return _shown(row)


# --- status ----------------------------------------------------------------------------------------------


def status() -> dict:
	from cloudy_core.translation import jobs

	counts = {
		r[0]: cint(r[1]) for r in frappe.db.sql(f"select state, count(*) from `{TABLE}` group by state")
	}
	day = utcnow() - dt.timedelta(days=1)
	recent = frappe.db.sql(
		f"""select count(*), avg(ms), max(ms) from `{TABLE}`
		where state = 'done' and ms is not null and updated > %s""",
		day,
	)[0]
	oldest = frappe.db.sql(
		f"select min(updated) from `{TABLE}` where state = 'pending' and priority = %s", NEW
	)[0][0]
	return {
		"settings": settings(),
		"participants": len(participants()),
		"counts": {k: counts.get(k, 0) for k in ("pending", "processing", "done", "failed", "skipped")},
		"last_day": {
			"done": cint(recent[0]),
			"average_ms": round(recent[1]) if recent[1] is not None else None,
			"longest_ms": cint(recent[2]) or None,
		},
		"waiting_since": utc_iso(oldest),
		"errors": [
			{"error": r[0], "count": cint(r[1])}
			for r in frappe.db.sql(
				f"select error, count(*) c from `{TABLE}` where state = 'failed' group by error order by c desc limit 5"
			)
		],
		"worker": jobs.worker_view(),
	}
