"""Names for scanned documents (D-174, D-182).

A PDF that arrives with `source.kind` "scan" (the iPhone scanner: Drive, "+", Scan) or "printer-escl" (the
integrated printer scanner) is read once: the office worker returns its text layer (Core `doctext`), and the
naming engine (`scannaming`, from the Cloudy Scan Bridge) proposes a name from the content: type, person,
issuer, date, or the document's own title. Nothing leaves the server and no text is kept: only the proposed
name, the type and which kinds of fields were found. Each account chooses:

  off      nothing is read;
  suggest  (default) a suggestion is shown in Drive and announced; renaming is the person's choice;
  auto     the file is renamed at once if its name is still the one it arrived with, with Undo.

A name already used in the folder gets the scan date, then the time, then Cloudy's "(2)"; nothing is ever
overwritten. Uncertain recognition leaves the timestamp name.
"""

from __future__ import annotations

import datetime as dt
import json
from zoneinfo import ZoneInfo

import frappe
from cloudy_core.api.router import ApiError
from frappe.utils import get_datetime, now_datetime

from cloudy_drive import drive

TABLE = "cloudy_drive_scan_name"
PREFS = "cloudy_drive_scan_prefs"
SCAN_KINDS = frozenset({"scan", "printer-escl"})
MODES = ("off", "suggest", "auto")
LANGS = ("en", "fr", "ar")
MAX_PEOPLE = 20


def ensure_tables() -> None:
	frappe.db.sql_ddl(
		f"""create table if not exists `{TABLE}` (
			node varchar(140) not null primary key,
			owner_user varchar(140) not null,
			state varchar(16) not null,
			original_name varchar(255) not null,
			suggestion varchar(255) null,
			alternates text null,
			doc_type varchar(32) null,
			fields varchar(255) null,
			applied_name varchar(255) null,
			previous_name varchar(255) null,
			created datetime(6) not null,
			updated datetime(6) not null,
			key owner_state (owner_user, state)
		) engine=InnoDB default charset=utf8mb4 collate=utf8mb4_unicode_ci"""
	)
	frappe.db.sql_ddl(
		f"""create table if not exists `{PREFS}` (
			user varchar(140) not null primary key,
			mode varchar(8) not null default 'suggest',
			known_people text null
		) engine=InnoDB default charset=utf8mb4 collate=utf8mb4_unicode_ci"""
	)


# --- preferences ----------------------------------------------------------------------------------------


def prefs(user: str) -> dict:
	ensure_tables()
	row = frappe.db.sql(f"select mode, known_people from `{PREFS}` where user = %s", user, as_dict=True)
	if not row:
		return {"mode": "suggest", "known_people": []}
	try:
		people = json.loads(row[0].known_people or "[]")
	except ValueError:
		people = []
	return {"mode": row[0].mode if row[0].mode in MODES else "suggest", "known_people": people}


def save_prefs(user: str, b: dict) -> dict:
	current = prefs(user)
	mode = b.get("mode", current["mode"])
	if mode not in MODES:
		raise ApiError(
			400, "validation_error", "Invalid request", errors=[{"field": "mode", "message": "unknown"}]
		)
	people = current["known_people"]
	if "known_people" in b:
		people = []
		for name in b.get("known_people") or []:
			name = " ".join(str(name).split())[:80]
			if len(name) >= 3 and name not in people:
				people.append(name)
		people = people[:MAX_PEOPLE]
	frappe.db.sql(
		f"""insert into `{PREFS}` (user, mode, known_people) values (%s, %s, %s)
		on duplicate key update mode = values(mode), known_people = values(known_people)""",
		(user, mode, json.dumps(people, ensure_ascii=False)),
	)
	return prefs(user)


# --- reading ------------------------------------------------------------------------------------------


def scan_naming(user: str) -> dict:
	"""Core hook `cloudy_scan_naming`: this person's naming mode and the names they said may appear in their
	documents (Smart Scan uses them for titles and for the original's name in Automatic mode)."""
	p = prefs(user)
	return {"mode": p["mode"], "known_people": list(p["known_people"])}


def is_scan(source: str | None) -> bool:
	"""A scanned document to name: the iPhone scanner, or an integrated scanner whose naming is not off."""
	try:
		data = json.loads(source) if source else {}
		return data.get("kind") in SCAN_KINDS and data.get("naming") != "off"
	except ValueError:
		return False


def on_file_added(node_id: str, source: str | None) -> None:
	"""After a new file is placed (inside the upload's commit): a scanned PDF is queued for reading."""
	if not is_scan(source):
		return
	n = drive.node(node_id)
	if not n or n.kind != "file" or (n.content_type or "").lower() != "application/pdf":
		return
	if prefs(n.owner_user)["mode"] == "off":
		return
	key = frappe.db.sql(
		"""select b.object_key from `tabDrive Version` v join `tabCloudy Object Ref` r on r.name = v.ref
		join `tabCloudy Blob` b on b.name = r.blob where v.name = %s""",
		n.current_version,
	)
	if not key:
		return
	now = now_datetime()
	frappe.db.sql(
		f"""insert into `{TABLE}` (node, owner_user, state, original_name, created, updated)
		values (%s, %s, 'reading', %s, %s, %s)
		on duplicate key update state = 'reading', original_name = values(original_name), updated = values(updated)""",
		(n.name, n.owner_user, n.title, now, now),
	)
	from cloudy_core.storage import doctext

	doctext.request("drive", n.name, n.owner_user, key[0][0])


def _scanned_at(n, user: str) -> dt.datetime:
	from cloudy_core.timeutil import system_zone

	created = get_datetime(n.creation).replace(tzinfo=system_zone())
	zone = frappe.db.get_value("User", user, "time_zone")
	try:
		return (
			created.astimezone(ZoneInfo(zone)).replace(tzinfo=None) if zone else created.replace(tzinfo=None)
		)
	except Exception:
		return created.replace(tzinfo=None)


def on_text(app: str, subject: str, owner_user: str, layout: dict | None) -> None:
	"""Core hook `cloudy_doctext_ready`: the text layer of a scanned PDF (None when it could not be read)."""
	if app != "drive":
		return
	from cloudy_drive.scannaming import naming

	ensure_tables()
	row = frappe.db.sql(f"select * from `{TABLE}` where node = %s for update", subject, as_dict=True)
	if not row or row[0].state != "reading":
		return
	row = row[0]
	n = drive.node(subject, lock=True)
	if not n or n.trashed:
		frappe.db.sql(f"delete from `{TABLE}` where node = %s", subject)
		return
	pages = (layout or {}).get("pages") or []
	text = "\f".join("\n".join(line["t"] for line in p.get("lines") or []) for p in pages)
	user = frappe.db.get_value("User", owner_user, ["full_name", "language"], as_dict=True) or frappe._dict()
	p = prefs(owner_user)
	people = [*p["known_people"], *([user.full_name] if user.full_name else [])]
	lang = (user.language or "en")[:2]
	name, info = naming.name_for(
		text,
		_scanned_at(n, owner_user),
		{"known_people": list(dict.fromkeys(people))},
		layout if pages else None,
		lang if lang in LANGS else "en",
	)
	# Kinds only, never values (the bridge's rule): the type and which fields were found.
	frappe.logger("cloudy_drive").info(
		{
			"event": "scan_named" if name else "scan_not_named",
			"type": info.get("type"),
			"fields": info.get("fields"),
		}
	)
	now = now_datetime()
	if not name:
		frappe.db.sql(f"update `{TABLE}` set state = 'none', updated = %s where node = %s", (now, subject))
		return
	frappe.db.sql(
		f"""update `{TABLE}` set state = 'ready', suggestion = %s, alternates = %s, doc_type = %s, fields = %s,
		updated = %s where node = %s""",
		(
			name,
			json.dumps(info.get("alternates") or [], ensure_ascii=False),
			info.get("type"),
			",".join(info.get("fields") or [])[:255],
			now,
			subject,
		),
	)
	if p["mode"] == "auto" and n.title == row.original_name:
		applied = _apply(owner_user, subject)
		_notify(owner_user, "drive.scan.renamed", n, applied["node"]["name"], row.original_name)
	else:
		_notify(owner_user, "drive.scan.name_suggested", n, name, n.title)


def _notify(user: str, kind: str, n, name: str, before: str) -> None:
	from cloudy_core import notifications

	notifications.notify(
		user,
		kind,
		{"name": name, "before": before},
		link=f"/drive/folders/{n.parent_node}?item={n.name}",
		group_key=f"{kind}:{n.parent_node}",
	)


# --- choices --------------------------------------------------------------------------------------------


def _row(user: str, node_id: str, lock: bool = True):
	ensure_tables()
	drive.require(node_id, user, "editor", lock=lock)
	row = frappe.db.sql(
		f"select * from `{TABLE}` where node = %s" + (" for update" if lock else ""), node_id, as_dict=True
	)
	if not row:
		raise ApiError(404, "not_found", "No name suggestion for this file")
	return row[0]


def _free(n, candidates: list[str]) -> str:
	for name in candidates:
		if name and not drive._taken(n.parent_node, drive.name_key(name), exclude=n.name):
			return name
	return drive.suggest_name(n.parent_node, candidates[0])


def _apply(user: str, node_id: str, name: str | None = None) -> dict:
	row = _row(user, node_id)
	n = drive.node(node_id, lock=True)
	if name is not None:
		chosen = _free(n, [drive.clean_name(name)])
	else:
		if not row.suggestion:
			raise ApiError(409, "no_suggestion", "There is no name suggestion for this file")
		chosen = _free(n, [row.suggestion, *json.loads(row.alternates or "[]")])
	previous = n.title
	if chosen != previous:
		drive.update(user, node_id, chosen, None, None)
	frappe.db.sql(
		f"""update `{TABLE}` set state = 'applied', applied_name = %s, previous_name = %s, updated = %s
		where node = %s""",
		(chosen, previous, now_datetime(), node_id),
	)
	return {"node": drive.view(drive.require(node_id, user), user), "previous": previous}


def apply(user: str, node_id: str, name: str | None = None) -> dict:
	"""Rename to the suggestion (or to `name`, the person's own edit), collision-safe."""
	return _apply(user, node_id, name)


def dismiss(user: str, node_id: str) -> None:
	_row(user, node_id)
	frappe.db.sql(
		f"update `{TABLE}` set state = 'dismissed', updated = %s where node = %s", (now_datetime(), node_id)
	)


def undo(user: str, node_id: str) -> dict:
	"""Back to the name before the suggestion was applied, while the file still has the applied name."""
	row = _row(user, node_id)
	n = drive.node(node_id, lock=True)
	if row.state != "applied" or n.title != row.applied_name:
		raise ApiError(409, "nothing_to_undo", "The name was changed since; rename it instead")
	drive.update(user, node_id, _free(n, [row.previous_name]), None, None)
	frappe.db.sql(
		f"update `{TABLE}` set state = 'ready', updated = %s where node = %s", (now_datetime(), node_id)
	)
	return {"node": drive.view(drive.require(node_id, user), user)}


def pending(user: str, folder: str | None = None, limit: int = 50) -> list[dict]:
	"""Suggestions waiting for the person (files still in Drive, not in the trash)."""
	ensure_tables()
	rows = frappe.db.sql(
		f"""select s.node, s.suggestion, s.doc_type, s.fields, s.updated, n.title, n.parent_node
		from `{TABLE}` s join `tabDrive Node` n on n.name = s.node
		where s.owner_user = %(user)s and s.state = 'ready' and n.trashed = 0
			and (%(folder)s is null or n.parent_node = %(folder)s)
		order by s.updated desc limit %(limit)s""",
		{"user": user, "folder": folder, "limit": int(limit)},
		as_dict=True,
	)
	return [
		{
			"id": r.node,
			"name": r.title,
			"suggestion": r.suggestion,
			"type": r.doc_type,
			"fields": [f for f in (r.fields or "").split(",") if f],
			"parent_id": r.parent_node,
			"updated_at": r.updated,
		}
		for r in rows
	]


def state_of(user: str, node_id: str) -> dict | None:
	ensure_tables()
	row = frappe.db.sql(
		f"select state, suggestion, applied_name, previous_name from `{TABLE}` where node = %s and owner_user = %s",
		(node_id, user),
		as_dict=True,
	)
	return dict(row[0]) if row else None


def cleanup() -> int:
	"""Daily: rows of files deleted for good, and settled rows older than 90 days."""
	ensure_tables()
	frappe.db.sql(
		f"delete s from `{TABLE}` s left join `tabDrive Node` n on n.name = s.node where n.name is null"
	)
	frappe.db.sql(
		f"""delete from `{TABLE}` where state in ('applied', 'dismissed', 'none')
		and updated < date_sub(%s, interval 90 day)""",
		now_datetime(),
	)
	return 0
