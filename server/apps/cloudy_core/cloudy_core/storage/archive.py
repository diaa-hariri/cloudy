"""ZIP downloads of several files (a Drive folder or selection, a Lens album or selection, a shared folder).

The app decides what the caller may read and hands Core a list of (reference, path in the archive). Core
keeps that list for the life of the link and signs an `archive` token bound to the same device, session
and share link as a single download. The transfer service fetches the list once when the download starts;
Core re-checks every reference then, so items deleted or unshared in between are left out.
"""

from __future__ import annotations

import os
import time
import uuid
from zoneinfo import ZoneInfo

import frappe
from frappe.utils import cint, get_system_timezone

from cloudy_core.api.router import ApiError

ARCHIVES_PATH = "/transfer/archive/"
KEY = "cloudy:archive:"
MAX_ENTRIES = 10_000
MAX_PATH = 400


def _segment(value: str) -> str:
	value = "".join(c for c in (value or "") if c >= " " and c not in '\\/:*?"<>|\x7f').strip().strip(".")
	return value[:120] or "file"


def clean_path(path: str) -> str:
	return "/".join(_segment(p) for p in (path or "").split("/") if p.strip())[:MAX_PATH] or "file"


def _unique(path: str, taken: set[str]) -> str:
	if path.lower() not in taken:
		taken.add(path.lower())
		return path
	stem, ext = os.path.splitext(path)
	n = 2
	while f"{stem} ({n}){ext}".lower() in taken:
		n += 1
	taken.add(f"{stem} ({n}){ext}".lower())
	return f"{stem} ({n}){ext}"


def issue(user: str, title: str, entries: list[tuple[str, str]]) -> dict:
	"""A signed ZIP link for `user` over `entries` [(ref id, path)], which the caller has authorised."""
	from cloudy_core.api.storage import clean_filename, link_claim, link_context
	from cloudy_core.settings import get_settings
	from cloudy_core.storage import signing

	if not entries:
		raise ApiError(409, "archive_empty", "There is nothing to download here")
	if len(entries) > MAX_ENTRIES:
		raise ApiError(413, "archive_too_large", "Too many files for one download", limit=MAX_ENTRIES)
	taken: set[str] = set()
	clean = [(ref, _unique(clean_path(path), taken)) for ref, path in entries]
	size = frappe.db.sql(
		"""select coalesce(sum(b.size), 0) from `tabCloudy Object Ref` r join `tabCloudy Blob` b
		on b.name = r.blob where r.name in %s""",
		(tuple(ref for ref, _ in clean),),
	)[0][0]
	ttl = max(600, cint(get_settings().download_ttl_minutes) * 60)
	expires = int(time.time()) + ttl
	archive_id = str(uuid.uuid4())
	device, epoch, session = link_context()
	frappe.cache.set_value(KEY + archive_id, {"user": user, "entries": clean}, expires_in_sec=ttl)
	token = signing.sign(
		{
			"typ": "archive",
			"jti": archive_id,
			"sub": user,
			"dev": device or "",
			"ep": epoch,
			"ss": session,
			"name": clean_filename(_segment(title)) + ".zip",
			"exp": expires,
			**link_claim(),
		}
	)
	return {"url": ARCHIVES_PATH + token, "expires_at": expires, "count": len(clean), "size": cint(size)}


def resolve(b: dict) -> dict:
	"""Internal (transfer): the entries of an archive that are still readable, in order."""
	from cloudy_core import links
	from cloudy_core.storage import engine, layout

	data = frappe.cache.get_value(KEY + b["id"])
	if not data or data.get("user") != b["user"]:
		raise ApiError(404, "not_found", "Not found")
	refs = [ref for ref, _ in data["entries"]]
	rows = {
		r.name: r
		for r in frappe.db.sql(
			"""select r.name, r.user, r.creation, b.state, b.object_key, b.storage_path, b.size from `tabCloudy Object Ref` r
			join `tabCloudy Blob` b on b.name = r.blob where r.name in %s""",
			(tuple(refs),),
			as_dict=True,
		)
	}
	user, link, device = b["user"], b.get("link") or "", b.get("device") or ""
	zone = ZoneInfo(get_system_timezone())
	out, checked = [], False
	for ref, path in data["entries"]:
		row = rows.get(ref)
		if not row or row.state not in engine.LIVE_BLOB_STATES:
			continue
		if not checked:  # device, session and account state once, with the full check of one entry
			try:
				engine.check_access(
					ref, row.object_key, user, device, b.get("epoch", 0), b.get("session") or "", link
				)
			except ApiError as e:
				if e.status != 404:
					raise
				continue
			checked = True
		elif link:
			if not links.covers(link, ref, user):
				continue
		elif row.user != user and not engine.ref_readable_by(ref, user):
			continue
		out.append(
			{
				"key": row.object_key,
				"object_path": layout.effective(row.object_key, row.storage_path),
				"size": cint(row.size),
				"path": path,
				"modified": int(row.creation.replace(tzinfo=zone).timestamp()) if row.creation else 0,
			}
		)
	if not out:
		raise ApiError(404, "not_found", "Not found")
	return {"entries": out}
