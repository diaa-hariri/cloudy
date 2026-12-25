"""Text in photos (OCR): screenshots, documents, receipts, signs, found by what they say.

The cloudy-ocr worker (tools/faces/cloudy_ocr.py) reads each photo's upright preview with PaddleOCR's
PP-OCRv5 models (Apache-2.0) through RapidOCR (Apache-2.0): text detection, text-line orientation, and
recognition for Latin scripts (English, French) and Arabic, the better reading kept per line. Immich
(v3.4.2) uses PP-OCR models too, without an Arabic recogniser. Everything runs on the home server.

Per asset, `cloudy_lens_ocr` keeps the lines as read (with their boxes, for showing where a match is)
and a normalised copy for search: lower case, Latin accents and Arabic diacritics removed, Arabic letter
variants unified (alef forms to bare alef, alef maqsura to yeh, teh marbuta to heh), so "ecole" finds "École" and an Arabic word finds the same word with its vowel marks. A FULLTEXT
index on the normalised copy answers word and prefix queries; quoted text must appear as a phrase.
OCR waits while face detection or smart search have work, so the machine learning workers do not all
run at once. Text never leaves the server and is not logged; it is deleted with the photo.
"""

from __future__ import annotations

import json
import re
import time
import unicodedata

import frappe
from cloudy_core.api.router import ApiError
from cloudy_core.apps import enabled as app_enabled
from frappe.utils import add_to_date, cint, flt, now_datetime

from cloudy_lens import lens_settings

MODEL = "PP-OCRv5-mobile (latin, arabic)"
TABLE = "cloudy_lens_ocr"
MAX_ATTEMPTS = 3
LEASE_MINUTES = 15
SETTINGS_KEY = "cloudy_lens_ocr"
WORKER_KEY = "cloudy:ocr:worker"
MAX_LINES = 400
MAX_TEXT = 20_000
DEFAULTS = {
	"enabled": True,
	"paused": False,
	"min_score": 0.6,  # lines read with less confidence are dropped
	"arabic": True,  # read lines in Arabic as well as in Latin scripts
	"batch": 4,
	"threads": 2,
	"idle_unload": 300,
}
LIMITS = {"min_score": (0.3, 0.95), "batch": (1, 16), "threads": (1, 4), "idle_unload": (30, 3600)}
# Videos are read on their preview frame (watermarks, captions, end cards): the same job as a photo's.
ELIGIBLE = """a.kind in ('photo', 'video') and a.hidden = 0 and a.trashed = 0 and a.media_state = 'ready'
	and exists (select 1 from `tabCloudy Media Item` m where m.name = a.`blob` and find_in_set('preview', m.variants))"""


def _invalid(field: str, message: str) -> ApiError:
	return ApiError(400, "validation_error", "Invalid request", errors=[{"field": field, "message": message}])


# --- text normalisation --------------------------------------------------------------------------------

_AR_MARKS = re.compile("[\u064b-\u065f\u0670\u0640]")  # tashkeel, superscript alef, tatweel
# Alef forms (with hamza above or below, madda, wasla) to bare alef, alef maqsura and yeh with hamza to yeh,
# teh marbuta to heh, waw with hamza to waw.
_AR_LETTERS = str.maketrans(
	{
		"\u0623": "\u0627",
		"\u0625": "\u0627",
		"\u0622": "\u0627",
		"\u0671": "\u0627",
		"\u0649": "\u064a",
		"\u0629": "\u0647",
		"\u0624": "\u0648",
		"\u0626": "\u064a",
	}
)
_NON_WORD = re.compile(r"[^\w]+", re.UNICODE)


def normalise(text: str) -> str:
	"""Search form of a text: lower case, no Latin accents, no Arabic diacritics, unified Arabic letters,
	words separated by single spaces. The same function prepares queries and stored text."""
	text = unicodedata.normalize("NFKC", text or "").lower()
	text = _AR_MARKS.sub("", text).translate(_AR_LETTERS)
	text = "".join(
		c for c in unicodedata.normalize("NFD", text) if not (unicodedata.combining(c) and c < "؀")
	)
	return " ".join(_NON_WORD.sub(" ", unicodedata.normalize("NFC", text)).split())


def match_clause(query: str, alias: str = "o") -> tuple[str, dict]:
	"""SQL condition for an OCR query: every word must appear (as a word or the start of one); quoted
	parts must appear as written. Words shorter than the index's minimum (3) are checked with LIKE."""
	phrases = [normalise(p) for p in re.findall(r'"([^"]+)"', query)]
	words = normalise(re.sub(r'"[^"]*"', " ", query)).split()
	for p in phrases:
		words += p.split()
	long_words = [w for w in dict.fromkeys(words) if len(w) >= 3]
	conds, params = [], {}
	if long_words:
		params["ocr_ft"] = " ".join(f"+{w}*" for w in long_words)
		conds.append(f"match({alias}.norm) against (%(ocr_ft)s in boolean mode)")
	for i, w in enumerate(dict.fromkeys(words)):
		if len(w) < 3:
			params[f"ocr_w{i}"] = f"%{w}%"
			conds.append(f"{alias}.norm like %(ocr_w{i})s")
	for i, p in enumerate(phrases):
		if p:
			params[f"ocr_p{i}"] = f"%{p}%"
			conds.append(f"{alias}.norm like %(ocr_p{i})s")
	if not conds:
		conds.append("0")
	return " and ".join(conds), params


# --- storage and settings ------------------------------------------------------------------------------


def ensure_table() -> None:
	"""Text per asset with a FULLTEXT index on the normalised copy (stop words off: "the" is a word too)."""
	if frappe.db.sql(f"show tables like '{TABLE}'"):
		return
	frappe.db.sql("set session innodb_ft_enable_stopword = 0")
	frappe.db.sql_ddl(
		f"""create table if not exists `{TABLE}` (
			asset char(36) character set ascii collate ascii_general_ci not null primary key,
			owner_user varchar(140) not null,
			model varchar(64) not null,
			text mediumtext not null,
			norm mediumtext not null,
			line_data mediumtext not null,
			created datetime(6) not null,
			key owner_user (owner_user),
			fulltext key norm (norm)
		) engine=InnoDB default charset=utf8mb4 collate=utf8mb4_unicode_ci"""
	)


def settings() -> dict:
	raw = frappe.db.get_global(SETTINGS_KEY)
	stored = json.loads(raw) if raw else {}
	return {**DEFAULTS, **{k: v for k, v in stored.items() if k in DEFAULTS}}


def save_settings(changes: dict) -> dict:
	current = settings()
	for key, value in changes.items():
		if key not in DEFAULTS:
			continue
		if isinstance(DEFAULTS[key], bool):
			current[key] = bool(value)
			continue
		low, high = LIMITS[key]
		value = float(value) if isinstance(DEFAULTS[key], float) else int(value)
		if not low <= value <= high:
			raise _invalid(key, f"between {low} and {high}")
		current[key] = value
	lens_settings.save(SETTINGS_KEY, json.dumps(current))
	return current


# --- queue ---------------------------------------------------------------------------------------------


def on_asset_ready(asset_id: str) -> None:
	"""New or re-made previews: read the photo (again)."""
	frappe.db.sql(
		f"""update `tabLens Asset` a set a.ocr_state = 'pending', a.ocr_attempts = 0, a.ocr_error = null
		where a.name = %s and {ELIGIBLE}""",
		asset_id,
	)


def queue(user: str | None = None, ids: list[str] | None = None, missing_only: bool = True) -> int:
	where, params = [ELIGIBLE], {}
	if user:
		where.append("a.owner_user = %(user)s")
		params["user"] = user
	if ids:
		where.append("a.name in %(ids)s")
		params["ids"] = tuple(ids)
	where.append(
		"(a.ocr_state is null or a.ocr_state = '')"
		if missing_only
		else "coalesce(a.ocr_state, '') <> 'processing'"
	)
	cond = " and ".join(where)
	count = cint(frappe.db.sql(f"select count(*) from `tabLens Asset` a where {cond}", params)[0][0])
	frappe.db.sql(
		f"update `tabLens Asset` a set a.ocr_state = 'pending', a.ocr_attempts = 0, a.ocr_error = null where {cond}",
		params,
	)
	return count


def retry_failed() -> int:
	count = cint(frappe.db.count("Lens Asset", {"ocr_state": "failed"}))
	frappe.db.sql(
		"update `tabLens Asset` set ocr_state = 'pending', ocr_attempts = 0, ocr_error = null where ocr_state = 'failed'"
	)
	return count


def forget_assets(asset_ids: list[str]) -> None:
	if asset_ids:
		frappe.db.sql(f"delete from `{TABLE}` where asset in %s", (tuple(asset_ids),))


def reset(user: str | None = None) -> int:
	if user:
		frappe.db.sql(f"delete from `{TABLE}` where owner_user = %s", user)
	else:
		frappe.db.sql(f"delete from `{TABLE}`")
	return queue(user=user, missing_only=False)


# --- worker protocol -----------------------------------------------------------------------------------


def _config(s: dict) -> dict:
	return {k: s[k] for k in ("threads", "idle_unload", "batch", "min_score", "arabic")}


def _busy_elsewhere() -> bool:
	"""Face detection or smart search still have work: OCR waits (one model family at a time)."""
	return bool(
		frappe.db.sql(
			"""select 1 from `tabLens Asset` where hidden = 0 and trashed = 0
			and (faces_state in ('pending', 'processing') or clip_state in ('pending', 'processing')) limit 1"""
		)
	)


ABANDONED = "The text reader stopped while reading this photo on every attempt"


def give_up_abandoned(now=None) -> int:
	"""Photos whose last lease ran out without a report (the worker stopped while reading them) are failed,
	so they show in Administration and can be retried from there, instead of staying in processing."""
	where = "ocr_state = 'processing' and ocr_leased_until < %s and ocr_attempts >= %s"
	args = (now or now_datetime(), MAX_ATTEMPTS)
	count = frappe.db.sql(f"select count(*) from `tabLens Asset` where {where}", args)[0][0]
	if count:
		frappe.db.sql(
			f"update `tabLens Asset` set ocr_state = 'failed', ocr_leased_until = null, ocr_error = %s where {where}",
			(ABANDONED, *args),
		)
	return count


def claim(b: dict) -> dict:
	"""Lease up to `batch` photos, most recently added first."""
	from cloudy_core.storage import workers

	s = settings()
	stats = b.get("stats") or {}
	frappe.cache.set_value(
		WORKER_KEY, {**stats, "seen_at": time.time()}, expires_in_sec=86400
	)  # a day: a stopped worker shows as silent
	allowed = workers.check_in(
		"ocr", b.get("worker", ""), b.get("contract"), b.get("tasks"), stats.get("version", "")
	)
	# Smart Scan pictures first (D-192): a person is waiting for them, and they do not depend on Lens.
	if "ocr" in allowed and not workers.migrating():
		from cloudy_core.docintel import service as scans

		scan_jobs = scans.ocr_claim(contract=cint(b.get("contract")))
		if scan_jobs:
			return {"jobs": scan_jobs, "paused": False, "config": _config(s)}
	# A storage migration, or Lens turned off (D-189): no work, and not an outdated worker.
	if workers.migrating() or not app_enabled("lens"):
		return {"jobs": [], "paused": True, "config": _config(s)}
	if "ocr" not in allowed:
		return {"jobs": [], "paused": True, "outdated": True, "config": _config(s)}
	if not s["enabled"] or s["paused"]:
		return {"jobs": [], "paused": True, "config": _config(s)}
	if _busy_elsewhere():
		return {"jobs": [], "paused": False, "waiting": True, "config": _config(s)}
	now = now_datetime()
	give_up_abandoned(now)
	rows = frappe.db.sql(
		"""select a.name, m.object_key from `tabLens Asset` a join `tabCloudy Media Item` m on m.name = a.`blob`
		where a.ocr_attempts < %(max)s and a.kind in ('photo', 'video') and a.hidden = 0 and a.trashed = 0
			and find_in_set('preview', m.variants)
			and (a.ocr_state = 'pending' or (a.ocr_state = 'processing' and a.ocr_leased_until < %(now)s))
		order by a.creation desc limit %(limit)s for update skip locked""",
		{"max": MAX_ATTEMPTS, "now": now, "limit": cint(s["batch"])},
		as_dict=True,
	)
	if not rows and cint(b.get("contract")) >= 3:  # frames of videos, to tell where they come from (D-217)
		from cloudy_lens import sources

		return {"jobs": sources.ocr_claim(), "paused": False, "config": _config(s)}
	leased = add_to_date(now, minutes=LEASE_MINUTES)
	for r in rows:
		frappe.db.sql(
			"""update `tabLens Asset` set ocr_state = 'processing', ocr_leased_until = %s,
			ocr_attempts = ocr_attempts + 1 where name = %s""",
			(leased, r.name),
		)
	return {
		"jobs": [{"asset": r.name, "key": r.object_key, "task": "ocr", "contract": 1} for r in rows],
		"paused": False,
		"config": _config(s),
	}


def _clean_lines(raw) -> list[dict]:
	out = []
	for line in (raw if isinstance(raw, list) else [])[:MAX_LINES]:
		if not isinstance(line, dict):
			continue
		text = " ".join(str(line.get("text") or "").split())[:500]
		box = line.get("box")
		if not text or not isinstance(box, list) or len(box) != 8:
			continue
		try:
			box = [round(min(1.0, max(0.0, float(v))), 4) for v in box]
		except TypeError, ValueError:
			continue
		out.append({"text": text, "score": round(flt(line.get("score")), 3), "box": box})
	return out


def report(b: dict) -> dict:
	"""Results of a batch: the lines read in each photo (possibly none), or an error."""
	accepted = 0
	now = now_datetime()
	for item in (b.get("results") or [])[:32]:
		if str(item.get("asset") or "").startswith("scan:"):
			from cloudy_core.docintel import service as scans

			accepted += 1 if scans.ocr_report(item) else 0
			continue
		if str(item.get("asset") or "").startswith("look:"):
			from cloudy_lens import sources

			accepted += 1 if sources.ocr_report(item) else 0
			continue
		row = frappe.db.sql(
			"select name, owner_user, ocr_state, ocr_attempts from `tabLens Asset` where name = %s for update",
			item.get("asset"),
			as_dict=True,
		)
		if not row or row[0].ocr_state != "processing":
			continue  # lease lost or the asset is gone
		a = row[0]
		if item.get("error") or not isinstance(item.get("lines"), list):
			final = bool(item.get("permanent")) or cint(a.ocr_attempts) >= MAX_ATTEMPTS
			frappe.db.set_value(
				"Lens Asset",
				a.name,
				{
					"ocr_state": "failed" if final else "pending",
					"ocr_leased_until": None,
					"ocr_error": str(item.get("error") or "invalid result")[:300],
				},
				update_modified=False,
			)
			continue
		lines = _clean_lines(item["lines"])
		text = "\n".join(line["text"] for line in lines)[:MAX_TEXT]
		frappe.db.sql(f"delete from `{TABLE}` where asset = %s", a.name)
		if text:
			frappe.db.sql(
				f"""insert into `{TABLE}` (asset, owner_user, model, text, norm, line_data, created)
				values (%s, %s, %s, %s, %s, %s, %s)""",
				(
					a.name,
					a.owner_user,
					MODEL,
					text,
					normalise(text),
					json.dumps(lines, ensure_ascii=False),
					now,
				),
			)
		frappe.db.set_value(
			"Lens Asset",
			a.name,
			{"ocr_state": "done", "ocr_leased_until": None, "ocr_error": None, "ocr_at": now},
			update_modified=False,
		)
		accepted += 1
	return {"accepted": accepted}


# --- reading -------------------------------------------------------------------------------------------


def text_of(user: str, asset_id: str) -> dict | None:
	"""The lines read in one of the user's photos (owner only), for the photo's details."""
	row = frappe.db.sql(
		f"select line_data from `{TABLE}` where asset = %s and owner_user = %s",
		(asset_id, user),
		as_dict=True,
	)
	if not row:
		return None
	lines = json.loads(row[0].line_data or "[]")
	return {"lines": [{"text": x["text"], "box": x["box"]} for x in lines]}


def indexed(user: str) -> int:
	return cint(
		frappe.db.sql(
			"select count(*) from `tabLens Asset` where owner_user = %s and ocr_state = 'done' and hidden = 0",
			user,
		)[0][0]
	)


# --- administration ------------------------------------------------------------------------------------


def admin_overview() -> dict:
	states = {
		(k or "new"): cint(v)
		for k, v in frappe.db.sql(
			f"select coalesce(a.ocr_state, ''), count(*) from `tabLens Asset` a where {ELIGIBLE} group by 1"
		)
	}
	with_text = cint(frappe.db.sql(f"select count(*) from `{TABLE}`")[0][0])
	failed = frappe.db.sql(
		"""select name as asset, owner_user, ocr_error as error, ocr_attempts as attempts, modified
		from `tabLens Asset` where ocr_state = 'failed' order by modified desc limit 50""",
		as_dict=True,
	)
	per_hour = cint(
		frappe.db.sql(
			"select count(*) from `tabLens Asset` where ocr_state = 'done' and ocr_at >= now() - interval 1 hour"
		)[0][0]
	)
	return {
		"settings": settings(),
		"states": states,
		"with_text": with_text,
		"per_hour": per_hour,
		"waiting_for_other_work": _busy_elsewhere(),
		"worker": frappe.cache.get_value(WORKER_KEY),
		"failed": failed,
		"model": {
			"name": MODEL,
			"engine": "RapidOCR 3.10 · ONNX Runtime (CPU)",
			"languages": "English, French and other Latin scripts; Arabic",
			"licence": "PaddleOCR PP-OCRv5 weights: Apache-2.0 · RapidOCR: Apache-2.0 · python-bidi: LGPL-3.0",
		},
	}


def admin_action(action: str, b: dict) -> dict:
	if action == "retry":
		return {"count": retry_failed()}
	if action == "scan":
		return {"count": queue(user=b.get("user"), missing_only=True)}
	if action == "reprocess":
		return {"count": reset(user=b.get("user"))}
	raise _invalid("action", "unknown action")
