"""The translation worker's side of the queue: lease, report, and what is known about the worker (D-216).

What somebody just wrote goes first and at once. Older texts wait until the server has nothing better to do: no
upload running, no media being prepared, and a low load. The worker itself decides whether there is memory for the
model (tools/translate) and says so with every request."""

from __future__ import annotations

import datetime as dt
import os
import time
import uuid

import frappe
from frappe.utils import cint

from cloudy_core.collab import utcnow
from cloudy_core.storage import workers
from cloudy_core.translation import (
	LANGS,
	LEASE_MINUTES,
	MAX_ATTEMPTS,
	NEW,
	OLD,
	TABLE,
	Source,
	digest,
	settings,
	sources,
)
from cloudy_core.translation.checks import believable

FAMILY = "translate"
WORKER_KEY = "cloudy:translate:worker"
SILENT_AFTER = 180


def claim(b: dict) -> dict:
	s = settings()
	stats = b.get("stats") or {}
	allowed = workers.check_in(
		FAMILY, b.get("worker", ""), b.get("contract"), b.get("tasks"), stats.get("version", "")
	)
	answer = {
		"jobs": [],
		"config": {"threads": s["threads"], "idle_unload": s["idle_unload"]},
		"waiting": None,
	}
	if not s["enabled"]:
		answer["waiting"] = "off"
	elif s["paused"]:
		answer["waiting"] = "paused"
	elif FAMILY not in allowed:
		answer["waiting"] = "storage" if workers.migrating() else "outdated"
	elif not b.get("ready", True):
		answer["waiting"] = "memory"
	elif s["daily"] and _given_today() >= s["daily"]:
		answer["waiting"] = "limit"
	else:
		_give_up(bool(b.get("fresh")))
		job = _next(NEW)
		if not job and _exists(OLD):
			answer["waiting"] = busy(cint(s["threads"]) if stats.get("loaded") else 0)
			job = None if answer["waiting"] else _next(OLD)
		if job:
			answer["jobs"] = [job]
			_given_today(1)
	frappe.cache.set_value(
		WORKER_KEY, {**stats, "waiting": answer["waiting"], "seen_at": time.time()}, expires_in_sec=86400
	)
	return answer


def _given_today(more: int = 0) -> int:
	"""Texts handed to the worker today, second tries and rewritten texts included."""
	key = f"cloudy:translate:given:{utcnow():%Y%m%d}"
	count = cint(frappe.cache.incrby(key, more) if more else frappe.cache.get(key))
	if more:
		frappe.cache.expire(key, 2 * 86400)
	return count


def busy(own_threads: int = 0) -> str | None:
	"""Why older texts wait."""
	if frappe.db.sql(
		"""select 1 from `tabCloudy Upload Session` where state = 'open'
		and last_activity_at > now() - interval 2 minute limit 1"""
	):
		return "transfers"
	if frappe.db.sql(
		"""select 1 from `tabCloudy Media Item` where state in ('pending', 'processing')
		or playback in ('pending', 'processing') limit 1"""
	):
		return "media"
	try:
		load, cpus = os.getloadavg()[0], os.cpu_count() or 1
	except OSError:
		return None
	return "load" if load - own_threads > cpus * 0.5 else None


def _exists(priority: int) -> bool:
	return bool(
		frappe.db.sql(f"select 1 from `{TABLE}` where state = 'pending' and priority = %s limit 1", priority)
	)


def _give_up(all_of_them: bool) -> None:
	"""A worker that stopped in the middle: the text is tried again, a bounded number of times. There is one worker, so
	when it starts anew every lease is an old one."""
	frappe.db.sql(
		f"""update `{TABLE}` set state = if(attempts >= %s, 'failed', 'pending'), lease = null, leased_until = null,
		error = 'worker_stopped' where state = 'processing' and (%s or leased_until < %s)""",
		(MAX_ATTEMPTS, all_of_them, utcnow()),
	)


def _next(priority: int) -> dict | None:
	known = sources()
	for _ in range(20):
		rows = frappe.db.sql(
			f"""select id, app, kind, item, field, hash from `{TABLE}` where state = 'pending' and priority = %s
			order by updated {"desc" if priority == OLD else "asc"} limit 1 for update skip locked""",
			priority,
			as_dict=True,
		)
		if not rows:
			return None
		row = rows[0]
		source = known.get((row["app"], row["kind"]))
		text = _text(source, row) if source else None
		if text is None:  # the record went, changed or its app is off: the sweep finds it again if needed
			frappe.db.sql(f"delete from `{TABLE}` where id = %s", row["id"])
			continue
		lease = str(uuid.uuid4())
		frappe.db.sql(
			f"""update `{TABLE}` set state = 'processing', attempts = attempts + 1, lease = %s, leased_until = %s
			where id = %s""",
			(lease, utcnow() + dt.timedelta(minutes=LEASE_MINUTES), row["id"]),
		)
		return {
			"id": int(row["id"]),
			"lease": lease,
			"task": FAMILY,
			"contract": 1,
			"hint": source.hints.get(row["field"], "text"),
			"usually": _usually(source, row["item"]),
			"text": text,
		}
	return None


def _usually(source: Source, item: str) -> str | None:
	"""The language the writer mostly wrote in lately, else that of their account. It only decides for words that
	exist in two languages ("Pain", "Dates"); the text itself always comes first."""
	found = frappe.db.sql(f"select {source.writer} from `{source.table}` s where s.id = %s", item, pluck=True)
	writer = found[0] if found else None
	if not writer:
		return None
	langs = frappe.db.sql(
		f"""select t.lang from `{TABLE}` t join `{source.table}` s on s.id = t.item
		where t.app = %s and t.kind = %s and t.state = 'done' and {source.writer} = %s order by t.id desc limit 20""",
		(source.app, source.kind, writer),
		pluck=True,
	)
	known = [lang for lang in langs if lang in LANGS]
	lang = (
		max(known, key=known.count)
		if len(known) >= 3
		else (frappe.db.get_value("User", writer, "language") or "")[:2]
	)
	return lang if lang in LANGS else None


def _text(source: Source, row: dict) -> str | None:
	found = frappe.db.sql(
		f"select s.`{source.columns[row['field']]}` from `{source.table}` s where s.id = %s and ({source.live})",
		row["item"],
	)
	text = found[0][0] if found else None
	return text if text and digest(text) == row["hash"] else None


def report(b: dict) -> dict:
	"""One text's result. It is dropped when the lease is lost or the original changed since."""
	rows = frappe.db.sql(
		f"select * from `{TABLE}` where id = %s and lease = %s and state = 'processing' for update",
		(b["id"], b["lease"]),
		as_dict=True,
	)
	if not rows:
		return {"accepted": False}
	row = rows[0]
	source = sources().get((row["app"], row["kind"]))
	text = _text(source, row) if source else None
	if text is None:
		frappe.db.sql(f"delete from `{TABLE}` where id = %s", row["id"])
		return {"accepted": False}
	now = utcnow()
	if b.get("error"):
		final = bool(b.get("permanent")) or cint(row["attempts"]) >= MAX_ATTEMPTS
		frappe.db.sql(
			f"""update `{TABLE}` set state = %s, error = %s, lease = null, leased_until = null, updated = %s
			where id = %s""",
			("failed" if final else "pending", b["error"][:80], now, row["id"]),
		)
		return {"accepted": True}
	lang = b.get("lang") if b.get("lang") in LANGS else "other"
	texts = b.get("texts") or {}
	values, doubtful = {}, []
	for target in LANGS:
		said = texts.get(target) if target != lang else None
		values[target] = said.strip() if isinstance(said, str) and said.strip() else None
		if target != lang and (
			target in (b.get("unsure") or []) or not believable(text, target, values[target])
		):
			doubtful.append(target)
	frappe.db.sql(
		f"""update `{TABLE}` set state = 'done', lang = %s, en = %s, fr = %s, ar = %s, doubtful = %s, manual = '',
		error = null, lease = null, leased_until = null, model = %s, ms = %s, updated = %s where id = %s""",
		(
			lang,
			*(values[t] for t in LANGS),
			",".join(doubtful),
			(b.get("model") or "")[:80],
			cint(b.get("ms")),
			now,
			row["id"],
		),
	)
	source.announce(row["item"])
	return {"accepted": True, "doubtful": doubtful}


def worker_view() -> dict:
	stats = frappe.cache.get_value(WORKER_KEY) or {}
	age = round(time.time() - stats["seen_at"]) if stats.get("seen_at") else None
	return {
		"seen": age is not None and age < SILENT_AFTER,
		"age": age,
		**{
			k: stats.get(k)
			for k in (
				"version",
				"engine",
				"model",
				"model_bytes",
				"model_ready",
				"loaded",
				"waiting",
				"rss",
				"peak_rss",
				"cpu_seconds",
				"uptime",
				"done",
				"failed",
				"average_ms",
				"load_ms",
				"available_memory",
			)
		},
	}
