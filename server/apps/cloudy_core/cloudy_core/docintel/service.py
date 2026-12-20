"""Smart Scan analyses (D-192): read a document once, propose what it means, keep nothing of its text.

An analysis belongs to the person who started it and lives ANALYSIS_MINUTES. Its text arrives one of three ways:
  * text: the iPhone read the pages on the device and sends their lines (the layout shared with doctext);
  * files: up to MAX_FILES pictures or one PDF uploaded through the transfer service as app "scan" (temporary
    references, released when the analysis ends); a PDF's text layer is read by the office worker (doctext),
    a picture by the Lens OCR worker on its preview (PP-OCRv5, Latin and Arabic, with a score per line). A PDF
    without a text layer (pictures of paper) has its pages rendered by the office worker ("docpages", at most
    eight) and read by the same OCR worker, one job per page, then joined in page order (D-194);
  * drive: a file already in Drive that the person can open (nothing is copied; Drive checks the permission).

Page layouts and the result sit in the cache only (expiring with the analysis); the table holds the analysis's
state, its owner and the references to release. Nothing of the text is logged.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json

import frappe
from frappe.utils import add_to_date, cint, getdate, now_datetime

from cloudy_core.api.router import ApiError

TABLE = "cloudy_scan"
APP = "scan"  # the storage references of uploaded scans
ANALYSIS_MINUTES = 30
READ_MINUTES = 8  # pages not read by then are given up: the person fills in the fields
OCR_LEASE_MINUTES = 3
PAGE_IMAGE_CONTRACT = 3  # OCR workers that read a rendered PDF page (`image`) instead of a preview
MAX_FILES = 8
MAX_FILE_BYTES = 40 * 1024 * 1024
SOURCES = ("agenda", "tempo", "home", "drive")
DESTINATIONS = ("agenda", "tempo", "drive")
PDF = "application/pdf"


PREFS = "cloudy_scan_prefs"


def ensure_table() -> None:
	frappe.db.sql_ddl(
		f"""create table if not exists `{PREFS}` (
			user varchar(140) not null primary key,
			save_original tinyint(1) null,
			agenda_folder varchar(140) null,
			tempo_folder varchar(140) null,
			modified datetime(6) not null
		) engine=InnoDB default charset=utf8mb4 collate=utf8mb4_unicode_ci"""
	)
	frappe.db.sql_ddl(
		f"""create table if not exists `{TABLE}` (
			name char(36) character set ascii not null primary key,
			owner_user varchar(140) not null,
			source varchar(16) not null,
			state varchar(16) not null,
			pages longtext not null,
			today date not null,
			fingerprint char(64) character set ascii null,
			created datetime(6) not null,
			expires datetime(6) not null,
			key owner (owner_user, created),
			key expiry (expires),
			key reading (state, created)
		) engine=InnoDB default charset=utf8mb4 collate=utf8mb4_unicode_ci"""
	)


# --- access ---------------------------------------------------------------------------------------------


def destinations(user: str) -> list[str]:
	from cloudy_core.apps import access_for

	access = access_for(user)
	return [d for d in DESTINATIONS if access.get(d)]


def require_source(user: str, source: str) -> list[str]:
	"""The destinations `user` may use; refused when the place the scan starts from is not one of them."""
	allowed = destinations(user)
	if not allowed or (source in DESTINATIONS and source not in allowed):
		raise ApiError(403, "app_unavailable", "Smart Scan needs Agenda, Tempo or Drive")
	return allowed


# --- rows -----------------------------------------------------------------------------------------------


def _row(analysis_id: str, user: str | None = None, lock: bool = False):
	ensure_table()
	row = frappe.db.sql(
		f"select * from `{TABLE}` where name = %s{' for update' if lock else ''}", analysis_id, as_dict=True
	)
	if not row or (user and row[0].owner_user != user):
		return None
	row = row[0]
	row.pages = json.loads(row.pages or "[]")
	return row


def _save_pages(row) -> None:
	frappe.db.sql(
		f"update `{TABLE}` set pages = %s, state = %s, fingerprint = %s where name = %s",
		(json.dumps(row.pages, separators=(",", ":")), row.state, row.fingerprint, row.name),
	)


def _cache_key(analysis_id: str, part: str) -> str:
	return f"cloudy:scan:{analysis_id}:{part}"


def _cache_set(analysis_id: str, part: str, value) -> None:
	frappe.cache.set_value(_cache_key(analysis_id, part), value, expires_in_sec=ANALYSIS_MINUTES * 60 + 120)


def _cache_get(analysis_id: str, part: str):
	return frappe.cache.get_value(_cache_key(analysis_id, part))


def _today(value: str | None) -> dt.date:
	"""The person's local date (sent by the client), trusted within two days of the server's."""
	server = getdate()
	try:
		day = dt.date.fromisoformat(value) if value else server
	except ValueError:
		day = server
	return day if abs((day - server).days) <= 2 else server


def _insert(user: str, analysis_id: str, source: str, today: dt.date, pages: list, state: str) -> None:
	now = now_datetime()
	frappe.db.sql(
		f"""insert into `{TABLE}` (name, owner_user, source, state, pages, today, created, expires)
		values (%s, %s, %s, %s, %s, %s, %s, %s)""",
		(
			analysis_id,
			user,
			source,
			state,
			json.dumps(pages, separators=(",", ":")),
			today,
			now,
			add_to_date(now, minutes=ANALYSIS_MINUTES),
		),
	)


LANGS = ("en", "fr", "ar")


def set_language(user: str, analysis_id: str, lang: str | None) -> None:
	"""The language the person is using Cloudy in (sent by the client): generated titles and names follow it,
	whatever the document's language. Kept with the analysis; another person's id is left alone."""
	lang = (lang or "")[:2].lower()
	if lang not in LANGS:
		return
	row = _row(analysis_id)
	if row is None or row.owner_user == user:
		_cache_set(analysis_id, "lang", lang)


def language(user: str, analysis_id: str) -> str:
	"""The client's language for this analysis, else the account's, else English."""
	lang = _cache_get(analysis_id, "lang") or (frappe.db.get_value("User", user, "language") or "en")[:2]
	return lang if lang in LANGS else "en"


def _existing(user: str, analysis_id: str):
	"""A retry of the same creation gets the same analysis; another person's id is refused."""
	row = _row(analysis_id)
	if row and row.owner_user != user:
		raise ApiError(409, "id_taken", "This id is already used")
	return row


# --- creation -------------------------------------------------------------------------------------------


def create_from_text(user: str, analysis_id: str, source: str, layout: dict, today: str | None) -> dict:
	require_source(user, source)
	row = _existing(user, analysis_id)
	if row:
		return view(row, user)
	day = _today(today)
	_insert(user, analysis_id, source, day, [{"kind": "device", "state": "done"}], "reading")
	_cache_set(analysis_id, "p0", _clean_device_layout(layout))
	return _finish(_row(analysis_id, lock=True), user)


def _clean_device_layout(layout) -> dict:
	"""The device's lines, bounded like the office worker's, plus each line's reader confidence."""
	from cloudy_core.storage import doctext

	out = doctext.clean(layout or {})
	raw_pages = (layout or {}).get("pages") or []
	for page, raw in zip(out["pages"], raw_pages, strict=False):
		raw_lines = [
			x for x in (raw.get("lines") or []) if isinstance(x, dict) and str(x.get("t") or "").strip()
		]
		for line, src in zip(page["lines"], raw_lines, strict=False):
			try:
				c = float(src.get("c", 1.0))
			except TypeError, ValueError:
				c = 1.0
			line["c"] = round(max(0.0, min(1.0, c)), 3)
	return out


def create_from_files(user: str, analysis_id: str, source: str, files: list[dict], today: str | None) -> dict:
	"""Transfer tickets for the scan's files (app "scan"); reading starts as each one is committed."""
	from cloudy_core.api.storage import UPLOADS_PATH, _device_epoch
	from cloudy_core.storage import engine

	require_source(user, source)
	row = _existing(user, analysis_id)
	if row:
		return {"analysis": view(row, user), "uploads": []}
	if not files or len(files) > MAX_FILES:
		raise ApiError(400, "validation_error", f"Send 1 to {MAX_FILES} files", field="files")
	pdfs = [f for f in files if (f.get("content_type") or "").lower() == PDF]
	if pdfs and len(files) > 1:
		raise ApiError(400, "validation_error", "Send one PDF, or pictures", field="files")
	from cloudy_core.storage.media import kind_of

	for f in files:
		ct = (f.get("content_type") or "").lower()
		if ct != PDF and kind_of(ct) != "image":
			raise ApiError(415, "unsupported_type", "Send a PDF or pictures", field="files")
		if cint(f.get("size")) <= 0 or cint(f.get("size")) > MAX_FILE_BYTES:
			raise ApiError(
				413, "file_too_large", "A file is too large for Smart Scan", max_bytes=MAX_FILE_BYTES
			)
	device, epoch = _device_epoch()
	day = _today(today)
	_insert(user, analysis_id, source, day, [], "uploading")
	row = _row(analysis_id, lock=True)
	uploads = []
	for i, f in enumerate(files):
		ct = (f.get("content_type") or "").lower()
		name = f"scan-{i + 1}" + (".pdf" if ct == PDF else "")
		result = engine.create_upload(user, device, epoch, APP, name, cint(f["size"]), ct, f.get("sha256"))
		page = {
			"kind": "pdf" if ct == PDF else "image",
			"ct": ct,
			"state": "uploading",
			"sha": f.get("sha256"),
		}
		if result.get("deduplicated"):
			ref = frappe.db.get_value(
				"Cloudy Object Ref", result["ref"]["id"], ["name", "blob"], as_dict=True
			)
			page.update(state="stored", ref=ref.name, blob=ref.blob)
			uploads.append({"index": i, "status": "completed"})
		else:
			page["upload"] = result["upload_id"]
			uploads.append(
				{
					"index": i,
					"status": "ticketed",
					"upload_id": result["upload_id"],
					"ticket": result["ticket"],
					"expires_at": result["expires_at"],
					"endpoint": UPLOADS_PATH,
				}
			)
		row.pages.append(page)
	row.state = "reading" if all(p["state"] == "stored" for p in row.pages) else "uploading"
	_save_pages(row)
	for i, p in enumerate(row.pages):
		if p["state"] == "stored":
			_start(row, i)
	_save_pages(row)
	return {"analysis": view(row, user), "uploads": uploads}


def create_from_drive(user: str, analysis_id: str, source: str, node_id: str, today: str | None) -> dict:
	"""A file already in Drive, read where it is (no copy). Drive decides whether `user` can open it."""
	require_source(user, source)
	if "drive" not in destinations(user):
		raise ApiError(403, "app_unavailable", "Drive is not available")
	row = _existing(user, analysis_id)
	if row:
		return view(row, user)
	hooks = frappe.get_hooks("cloudy_scan_file")
	if not hooks:
		raise ApiError(404, "not_found", "Not found")
	f = frappe.get_attr(hooks[-1])(user, node_id)
	ct = (f.get("content_type") or "").lower()
	from cloudy_core.storage.media import kind_of

	if ct != PDF and kind_of(ct) != "image":
		raise ApiError(415, "unsupported_type", "Smart Scan reads PDFs and pictures")
	page = {
		"kind": "pdf" if ct == PDF else "image",
		"ct": ct,
		"state": "stored",
		"blob": f["blob"],
		"drive": node_id,
	}
	_insert(user, analysis_id, source, _today(today), [page], "reading")
	row = _row(analysis_id, lock=True)
	_start(row, 0)
	_save_pages(row)
	return view(row, user)


# --- reading --------------------------------------------------------------------------------------------


def _object_key(blob: str) -> str | None:
	return frappe.db.get_value("Cloudy Blob", {"name": blob, "state": "committed"}, "object_key")


def _start(row, i: int) -> None:
	from cloudy_core.storage import doctext, media

	page = row.pages[i]
	key = _object_key(page["blob"])
	if not key:
		page["state"] = "failed"
		return
	if page["kind"] == "pdf":
		doctext.request(APP, f"{row.name}:{i}", row.owner_user, key)
		page["state"] = "text"
	else:
		media.ensure_item(page["blob"], key, page["ct"])
		page["state"] = "ocr"


def on_upload_committed(upload_id: str, ref, user: str, app: str) -> None:
	"""Core hook `cloudy_upload_committed`: a scan's file arrived; its reading starts."""
	if app != APP:
		return
	ensure_table()
	found = frappe.db.sql(
		f"select name from `{TABLE}` where owner_user = %s and state in ('uploading', 'reading') and pages like %s",
		(user, f'%"upload":"{upload_id}"%'),
	)
	if not found:
		return  # the analysis ended meanwhile: its reference is released by expire()
	row = _row(found[0][0], lock=True)
	for i, p in enumerate(row.pages):
		if p.get("upload") == upload_id and p["state"] == "uploading":
			p.update(state="stored", ref=ref.name, blob=ref.blob)
			_start(row, i)
	if all(p["state"] != "uploading" for p in row.pages):
		row.state = "reading"
	_save_pages(row)


def _page_of(subject: str):
	analysis_id, _, index = subject.partition(":")
	row = _row(analysis_id, lock=True)
	if not row or row.state not in ("uploading", "reading") or not index.isdigit():
		return None, None
	i = int(index)
	return (row, i) if i < len(row.pages) else (None, None)


def on_text(app: str, subject: str, owner_user: str, layout: dict | None) -> None:
	"""Core hook `cloudy_doctext_ready`: a scanned PDF's text layer (None when it could not be read)."""
	if app != APP:
		return
	row, i = _page_of(subject)
	if row is None or row.pages[i]["state"] != "text":
		return
	pages = (layout or {}).get("pages") or []
	if layout is None:
		row.pages[i]["state"] = "failed"
	elif not any(p.get("lines") for p in pages):
		# A PDF of pictures without a text layer: its pages are rendered for the OCR worker (D-194).
		from cloudy_core.storage import doctext

		key = _object_key(row.pages[i]["blob"])
		if key:
			doctext.request(APP, subject, owner_user, key, task="docpages")
			row.pages[i]["state"] = "render"
		else:
			row.pages[i]["state"] = "failed"
	else:
		_cache_set(row.name, f"p{i}", layout)
		row.pages[i]["state"] = "done"
	_save_pages(row)
	_maybe_finish(row)


def on_pages(app: str, subject: str, owner_user: str, result: dict | None) -> None:
	"""Core hook `cloudy_docpages_ready`: a PDF without a text layer was rendered (None: it could not be)."""
	if app != APP:
		return
	row, i = _page_of(subject)
	if row is None or row.pages[i]["state"] != "render":
		return
	count = cint((result or {}).get("rendered"))
	if result is None:
		row.pages[i]["state"] = "failed"
	elif count < 1:
		row.pages[i]["state"] = "no_text"
	else:
		row.pages[i].update(
			state="ocr_pdf", render=str(result["job"]), sub=[{"s": "ocr"} for _ in range(count)]
		)
	_save_pages(row)
	_maybe_finish(row)


def _pdf_jobs(name: str, i: int, page: dict, now, room: int) -> list[dict]:
	"""OCR jobs for the rendered pages of one PDF that are not read or leased yet (at most `room`)."""
	key = _object_key(page["blob"])
	jobs = []
	for j, sub in enumerate(page.get("sub") or []):
		if len(jobs) >= room:
			break
		leased = sub["s"] == "leased" and str(sub.get("until") or "") > str(now)
		if sub["s"] not in ("ocr", "leased") or leased or not key:
			continue
		sub.update(
			s="leased",
			until=str(add_to_date(now, minutes=OCR_LEASE_MINUTES)),
			tries=cint(sub.get("tries")) + 1,
		)
		jobs.append(
			{
				"asset": f"scan:{name}:{i}:{j}",
				"key": key,
				"image": f".scanpages/{page['render']}/page-{j + 1}.png",
				"task": "ocr",
				"contract": PAGE_IMAGE_CONTRACT,
			}
		)
	return jobs


def ocr_claim(limit: int = 2, contract: int = PAGE_IMAGE_CONTRACT) -> list[dict]:
	"""Pictures of analyses whose preview is ready, and rendered pages of PDFs without a text layer (workers of
	PAGE_IMAGE_CONTRACT), for the OCR worker (asked by a person: before Lens's work)."""
	ensure_table()
	now = now_datetime()
	rows = frappe.db.sql(
		f"""select name from `{TABLE}` where state = 'reading' and expires > %s and pages like '%%"state":"ocr%%'
		order by created limit 20 for update skip locked""",
		now,
	)
	jobs = []
	for (name,) in rows:
		row = _row(name)
		changed = False
		for i, p in enumerate(row.pages):
			if len(jobs) >= limit:
				break
			if p["state"] == "ocr_pdf":
				if cint(contract) >= PAGE_IMAGE_CONTRACT:
					more = _pdf_jobs(name, i, p, now, limit - len(jobs))
					changed = changed or bool(more)
					jobs.extend(more)
				continue
			leased = p["state"] == "ocr_leased" and str(p.get("until") or "") > str(now)
			if p["state"] not in ("ocr", "ocr_leased") or leased:
				continue
			item = frappe.db.get_value(
				"Cloudy Media Item", p["blob"], ["state", "variants", "object_key"], as_dict=True
			)
			if not item:
				continue
			if item.state == "failed":
				p["state"] = "failed"
				changed = True
				continue
			if "preview" not in (item.variants or "").split(","):
				continue
			p.update(state="ocr_leased", until=str(add_to_date(now, minutes=OCR_LEASE_MINUTES)))
			p["tries"] = cint(p.get("tries")) + 1
			changed = True
			jobs.append({"asset": f"scan:{name}:{i}", "key": item.object_key, "task": "ocr", "contract": 1})
		if changed:
			_save_pages(row)
			_maybe_finish(row)
	return jobs


def _pdf_report(row, i: int, j: int, item: dict) -> bool:
	"""The OCR worker's lines for rendered page j of PDF i; the PDF is read once every page is."""
	page = row.pages[i]
	subs = page.get("sub") or []
	if page["state"] != "ocr_pdf" or j >= len(subs) or subs[j]["s"] != "leased":
		return False
	sub = subs[j]
	if item.get("error") or not isinstance(item.get("lines"), list):
		sub["s"] = "failed" if item.get("permanent") or cint(sub.get("tries")) >= 3 else "ocr"
	else:
		_cache_set(row.name, f"p{i}.{j}", _layout_from_ocr(item["lines"]))
		sub["s"] = "done"
	if all(x["s"] in ("done", "failed") for x in subs):
		_join_pdf(row, i)
	_save_pages(row)
	_maybe_finish(row)
	return True


def _join_pdf(row, i: int) -> None:
	"""The pages read of PDF i, in page order, as its layout (a page not read is left out)."""
	page = row.pages[i]
	pages = []
	for j, sub in enumerate(page.get("sub") or []):
		layout = _cache_get(row.name, f"p{i}.{j}") if sub["s"] == "done" else None
		pages.extend((layout or {}).get("pages") or [])
		frappe.cache.delete_value(_cache_key(row.name, f"p{i}.{j}"))
	if any(p.get("lines") for p in pages):
		_cache_set(row.name, f"p{i}", {"pages": pages})
		page["state"] = "done"
	else:
		page["state"] = "no_text" if any(s["s"] == "done" for s in page.get("sub") or []) else "failed"


def ocr_report(item: dict) -> bool:
	"""The OCR worker's lines for one picture of an analysis (asset "scan:<analysis>:<page>"), or for one
	rendered page of a PDF ("scan:<analysis>:<file>:<page>")."""
	analysis, _, rest = str(item.get("asset") or "")[5:].partition(":")
	index, _, sub = rest.partition(":")
	if sub:
		row, i = _page_of(f"{analysis}:{index}")
		return bool(row) and sub.isdigit() and _pdf_report(row, i, int(sub), item)
	row, i = _page_of(f"{analysis}:{index}")
	if row is None or row.pages[i]["state"] != "ocr_leased":
		return False
	page = row.pages[i]
	if item.get("error") or not isinstance(item.get("lines"), list):
		page["state"] = "failed" if item.get("permanent") or cint(page.get("tries")) >= 3 else "ocr"
	else:
		_cache_set(row.name, f"p{i}", _layout_from_ocr(item["lines"]))
		page["state"] = "done"
	_save_pages(row)
	_maybe_finish(row)
	return True


def _layout_from_ocr(lines: list) -> dict:
	"""The OCR worker's lines (normalised quadrilaterals) in the shared layout, with each line's score."""
	out = []
	for line in lines[:400]:
		if not isinstance(line, dict):
			continue
		text = " ".join(str(line.get("text") or "").split())[:300]
		box = line.get("box")
		if not text or not isinstance(box, list) or len(box) != 8:
			continue
		try:
			xs = [float(v) for v in box[0::2]]
			ys = [float(v) for v in box[1::2]]
			score = float(line.get("score") or 0)
		except TypeError, ValueError:
			continue
		out.append(
			{
				"t": text,
				"x": round(min(xs) * 1000, 1),
				"y": round(min(ys) * 1000, 1),
				"w": round((max(xs) - min(xs)) * 1000, 1),
				"s": round(max(0.1, (max(ys) - min(ys)) * 1000), 1),
				"c": round(max(0.0, min(1.0, score)), 3),
			}
		)
	return {"pages": [{"w": 1000.0, "h": 1000.0, "lines": out}]}


TERMINAL = ("done", "failed", "no_text")


def _maybe_finish(row) -> None:
	if row.state == "reading" and all(p["state"] in TERMINAL for p in row.pages):
		_finish(row, row.owner_user)


def _finish(row, user: str) -> dict:
	"""All pages read (or given up): analyse them together, in their order, and keep the result for a while."""
	from cloudy_core import collab
	from cloudy_core.docintel.analyze import analyze

	pages = []
	for i, p in enumerate(row.pages):
		layout = _cache_get(row.name, f"p{i}") if p["state"] == "done" else None
		pages.extend((layout or {}).get("pages") or [])
	people, me = [], None
	if "agenda" in destinations(user):
		# Active accounts holding Agenda's role while Agenda is on (the participant picker's list).
		for p in collab.people("agenda", user):
			people.append({"id": p["id"], "name": p["name"]})
			if p.get("me"):
				me = p["id"]
	lang = language(user, row.name)
	prefs_naming = naming_prefs(user)
	result = analyze(
		layout={"pages": pages},
		source=row.source,
		today=getdate(row.today),
		people=people,
		lang=lang,
		hints=prefs_naming["known_people"],
		me=me,
	)
	result["document_name"] = _document_name(pages, people, prefs_naming, lang, user)
	result["unread_pages"] = sum(1 for p in row.pages if p["state"] in ("failed", "no_text"))
	_cache_set(row.name, "result", result)
	for i, p in enumerate(row.pages):
		# The result is all that is needed now, except the pictures' lines: the searchable PDF saved in Drive needs
		# them (page_text); they go with the analysis (discard, expiry), at most ANALYSIS_MINUTES later.
		if p.get("kind") != "image":
			frappe.cache.delete_value(_cache_key(row.name, f"p{i}"))
	row.fingerprint = fingerprint(result, [p.get("sha") for p in row.pages if p.get("sha")])
	row.state = "ready"
	_save_pages(row)
	return view(row, user)


def naming_prefs(user: str) -> dict:
	"""The person's naming of scanned documents (Drive, hook `cloudy_scan_naming`): {mode: off|suggest|auto,
	known_people: names that may appear}. The names are recognition hints for titles and file names only, never
	accounts or access. Without Drive: off."""
	out = {"mode": "off", "known_people": []}
	for path in frappe.get_hooks("cloudy_scan_naming") or []:
		try:
			got = frappe.get_attr(path)(user) or {}
			out = {
				"mode": got.get("mode") if got.get("mode") in ("off", "suggest", "auto") else "off",
				"known_people": [n for n in got.get("known_people") or [] if isinstance(n, str)][:40],
			}
		except Exception:
			frappe.log_error(title="Cloudy scan naming hook failed")
	return out


def _document_name(pages: list, people: list[dict], prefs_naming: dict, lang: str, user: str) -> dict:
	"""The name the original would get from Drive's shared naming engine, with what Smart Scan knows besides (the
	accounts of this server the document may name). Only used as it is in Automatic mode; None when uncertain (the
	client keeps the timestamp name). Never logged."""
	from cloudy_core.collab import utcnow
	from cloudy_core.docintel import naming
	from cloudy_core.timeutil import utc_to_wall

	mode = prefs_naming["mode"]
	if mode == "off" or not pages:
		return {"mode": mode, "name": None}
	text = "\f".join("\n".join(line.get("t") or "" for line in p.get("lines") or []) for p in pages)
	zone = frappe.db.get_value("User", user, "time_zone") or "Europe/Zurich"
	try:
		scanned = utc_to_wall(utcnow(), zone)
	except Exception:
		scanned = now_datetime()
	known = list(
		dict.fromkeys([*prefs_naming["known_people"], *(p["name"] for p in people if p.get("name"))])
	)
	# The title engine needs each line's place and size; a layout without them is named from its text alone.
	sized = all(line.get("s") and "x" in line for p in pages for line in p.get("lines") or [])
	name = None
	for layout in ([{"pages": pages}] if sized else []) + [None]:
		try:
			name, _info = naming.name_for(text, scanned, {"known_people": known}, layout, lang)
			break
		except Exception:  # an unusual layout: try the text alone, else the timestamp name
			name = None
	return {"mode": mode, "name": name[:-4] if name and name.endswith(".pdf") else name}


def fingerprint(result: dict, hashes: list[str]) -> str:
	"""Identifies the same document scanned again: its file hashes, else its main proposed values."""
	if hashes:
		basis = "files:" + ",".join(sorted(hashes))
	else:
		a, o = result["appointment"], result["obligation"]
		parts = [
			(a.get("date") or {}).get("value"),
			(a.get("start") or {}).get("value"),
			(a.get("title") or {}).get("value"),
			(o.get("amount") or {}).get("value"),
			(o.get("suggested_due") or {}).get("value"),
			(o.get("issuer") or {}).get("value"),
			# every appointment of the document (a card with several dates has no main date)
			[
				[(i["date"] or {}).get("value"), (i.get("start") or {}).get("value")]
				for i in a.get("items") or []
			],
		]
		basis = "values:" + json.dumps(parts, ensure_ascii=False)
	return hashlib.sha256(basis.encode()).hexdigest()


# --- reading back, ending -------------------------------------------------------------------------------


def _give_up_slow(row) -> None:
	"""Pages still unread after READ_MINUTES (no OCR worker, a stuck queue): finish with what was read."""
	if row.state in ("uploading", "reading") and now_datetime() > add_to_date(
		row.created, minutes=READ_MINUTES
	):
		for i, p in enumerate(row.pages):
			if p["state"] == "ocr_pdf":
				_join_pdf(row, i)  # the pages read so far still count
			if p["state"] not in TERMINAL:
				p["state"] = "failed"
		row.state = "reading"
		_finish(row, row.owner_user)


def view(row, user: str) -> dict:
	out = {
		"id": row.name,
		"source": row.source,
		"state": row.state,
		"pages": len(row.pages),
		"pages_read": sum(1 for p in row.pages if p["state"] == "done"),
		"expires_at": str(row.expires),
		"destinations": destinations(user),
		"drive_file": next((p.get("drive") for p in row.pages if p.get("drive")), None),
		"result": None,
		"duplicates": [],
	}
	if row.state == "ready":
		out["result"] = _cache_get(row.name, "result")
		if out["result"] is None:
			out["state"] = "expired"
		else:
			out["duplicates"] = duplicates(user, row.fingerprint, out["drive_file"])
	return out


def duplicates(user: str, fp: str | None, document: str | None = None) -> list[dict]:
	"""Records the person already made from the same document (Agenda, Tempo: hook `cloudy_scan_duplicates`): the
	same fingerprint, or, for a Drive file, records already linked to that file."""
	if not fp and not document:
		return []
	out = []
	for path in frappe.get_hooks("cloudy_scan_duplicates") or []:
		try:
			out.extend(frappe.get_attr(path)(user, fp, document) or [])
		except Exception:
			frappe.log_error(title="Cloudy scan duplicates hook failed")
	return out[:10]


def get(user: str, analysis_id: str, with_text: bool = False) -> dict:
	row = _row(analysis_id, user, lock=True)
	if not row:
		raise ApiError(404, "not_found", "Not found")
	_give_up_slow(row)
	row = _row(analysis_id, user)
	out = view(row, user)
	if with_text and out["state"] == "ready":
		out["text"] = page_text(row)
	return out


def page_text(row) -> list:
	"""The lines read on each picture, with their place (thousandths of the page), for the owner's browser to put an
	invisible text layer under each picture of the PDF it saves in Drive (searchable, like the iPhone's and the
	scanner's). Null for a PDF page or a page not read. Served to the analysis's owner only, never logged."""
	out = []
	for i, p in enumerate(row.pages):
		layout = _cache_get(row.name, f"p{i}") if p.get("kind") == "image" and p["state"] == "done" else None
		page = (layout or {}).get("pages", [None])[0] if layout else None
		out.append(
			{
				"lines": [
					{k: line[k] for k in ("t", "x", "y", "w", "s") if k in line} for line in page["lines"]
				]
			}
			if page
			else None
		)
	return out


def fingerprint_of(user: str, analysis_id: str | None) -> str | None:
	"""For apps saving a record from an analysis: its fingerprint, only for the analysis's owner."""
	if not analysis_id:
		return None
	row = _row(analysis_id, user)
	return row.fingerprint if row else None


def discard(user: str, analysis_id: str) -> None:
	row = _row(analysis_id, user, lock=True)
	if row:
		_end(row)


def _end(row) -> None:
	from cloudy_core.storage import doctext, engine

	for i, p in enumerate(row.pages):
		if p.get("kind") == "pdf":
			doctext.withdraw(APP, f"{row.name}:{i}")
		frappe.cache.delete_value(_cache_key(row.name, f"p{i}"))
		for j in range(len(p.get("sub") or [])):
			frappe.cache.delete_value(_cache_key(row.name, f"p{i}.{j}"))
		if p.get("ref"):
			try:
				# release: when nothing else uses the file (it was not saved to Drive), its bytes go at once
				engine.drop_ref(row.owner_user, p["ref"], release=True)
			except ApiError:
				pass  # already gone
	frappe.cache.delete_value(_cache_key(row.name, "result"))
	frappe.cache.delete_value(_cache_key(row.name, "lang"))
	frappe.db.sql(f"delete from `{TABLE}` where name = %s", row.name)


def expire() -> int:
	"""Scheduled: analyses past their time end, with their temporary files; uploads never finished too."""
	ensure_table()
	names = [
		r[0]
		for r in frappe.db.sql(f"select name from `{TABLE}` where expires < %s limit 200", now_datetime())
	]
	for name in names:
		row = _row(name, lock=True)
		if row:
			_end(row)
	# A scan file committed after its analysis ended has no analysis to release it: dropped here.
	orphans = frappe.db.sql(
		"""select r.name, r.user from `tabCloudy Object Ref` r where r.app = %s and r.creation < %s limit 200""",
		(APP, add_to_date(now_datetime(), minutes=-(ANALYSIS_MINUTES + 15))),
	)
	from cloudy_core.storage import engine

	for ref, user in orphans:
		try:
			engine.drop_ref(user, ref, release=True)
		except ApiError:
			pass
	frappe.db.commit()
	return len(names)


def purge_user(user: str) -> None:
	"""Account deletion: the person's analyses, their temporary files and their settings."""
	ensure_table()
	frappe.db.sql(f"delete from `{PREFS}` where user = %s", user)
	for (name,) in frappe.db.sql(f"select name from `{TABLE}` where owner_user = %s", user):
		row = _row(name, lock=True)
		if row:
			_end(row)


# --- preferences ----------------------------------------------------------------------------------------


def _folder(user: str, node_id: str | None) -> dict | None:
	"""A default folder as Drive shows it to `user` now: {id, name, available}. Drive decides (hook)."""
	if not node_id:
		return None
	hooks = frappe.get_hooks("cloudy_scan_folder")
	info = frappe.get_attr(hooks[-1])(user, node_id) if hooks else None
	return info or {"id": node_id, "name": None, "available": False}


def prefs(user: str) -> dict:
	"""Smart Scan's settings for `user`: keep the original in Drive (default on with Drive), and where."""
	ensure_table()
	row = frappe.db.sql(f"select * from `{PREFS}` where user = %s", user, as_dict=True)
	row = row[0] if row else frappe._dict()
	drive = "drive" in destinations(user)
	save = drive if row.get("save_original") is None else bool(row.save_original) and drive
	return {
		"drive": drive,
		"save_original": save,
		"agenda_folder": _folder(user, row.get("agenda_folder")) if drive else None,
		"tempo_folder": _folder(user, row.get("tempo_folder")) if drive else None,
	}


def save_prefs(user: str, body: dict) -> dict:
	ensure_table()
	current = frappe.db.sql(f"select * from `{PREFS}` where user = %s", user, as_dict=True)
	current = current[0] if current else frappe._dict()
	values = {
		"save_original": current.get("save_original"),
		"agenda_folder": current.get("agenda_folder"),
		"tempo_folder": current.get("tempo_folder"),
	}
	if "save_original" in body:
		values["save_original"] = 1 if body["save_original"] else 0
	for key in ("agenda_folder", "tempo_folder"):
		if key in body:
			node = body[key]
			if node:
				info = _folder(user, node)
				if not info or not info.get("available"):
					raise ApiError(404, "not_found", "Folder not found", field=key)
			values[key] = node or None
	frappe.db.sql(
		f"""insert into `{PREFS}` (user, save_original, agenda_folder, tempo_folder, modified)
		values (%(user)s, %(save_original)s, %(agenda_folder)s, %(tempo_folder)s, %(now)s)
		on duplicate key update save_original = values(save_original), agenda_folder = values(agenda_folder),
			tempo_folder = values(tempo_folder), modified = values(modified)""",
		{"user": user, "now": now_datetime(), **values},
	)
	return prefs(user)
