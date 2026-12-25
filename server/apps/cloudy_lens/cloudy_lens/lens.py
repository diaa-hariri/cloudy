"""Lens service layer: a personal photo and video library on Core's storage engine.

Assets reference a Core Object Ref; their bytes, metadata and derived images belong to the Blob
(Cloudy Media Item). Exact duplicates are refused: Core deduplicates an owner's identical uploads into
one Blob, so a second asset on the same Blob is never created. Copies in other files and similar shots
are found and reviewed by dupes.py; stacks (stacks.py) group shots under one cover.
"""

from __future__ import annotations

import datetime as dt
import json
import time
import uuid

import frappe
from cloudy_core.api.router import ApiError
from cloudy_core.storage import media
from cloudy_core.storage.engine import usage_changed
from cloudy_core.timeutil import to_iso, to_system
from frappe.utils import add_days, cint, flt, now_datetime

from cloudy_lens import placement

VIEWS = ("timeline", "favorites", "archive", "trash", "album", "person", "place", "locked", "partner", "day")
TRASH_DAYS = 30
ALBUM_LIMIT = 10_000
ASSET_FIELDS = (
	"name, owner_user, ref, `blob`, filename, content_type, kind, size, sha256, taken_at, taken_source, "
	"width, height, duration, phash, media_state, favorite, archived, trashed, trashed_at, creation, "
	"live_video, hidden, locked, geo_mode, geo_latitude, geo_longitude, geo_place_name, geo_place_region, geo_place_country, "
	"stack"
)


# --- assets ----------------------------------------------------------------------------------------------


def _shared_with(asset_id: str, user: str) -> bool:
	"""The asset is in an album the user owns or that is shared with them (or is the motion part of a
	photo that is): album members see each other's contributions. Or its owner shares their library with
	the user (partner sharing: the timeline, not the archive, the trash or the locked folder)."""
	params = {"user": user, "asset": asset_id}
	return bool(
		frappe.db.sql(
			"""select 1 from `tabLens Album Item` i join `tabLens Album` al on al.name = i.album
			join `tabLens Asset` a on a.name = i.asset
			where a.trashed = 0 and a.locked = 0 and (i.asset = %(asset)s or a.live_video = %(asset)s)
				and (al.owner_user = %(user)s or exists (select 1 from `tabLens Album Share` sh
					where sh.album = al.name and sh.user = %(user)s))
			limit 1""",
			params,
		)
		or frappe.db.sql(
			"""select 1 from `tabLens Asset` a join `tabLens Partner` p on p.owner_user = a.owner_user
			where p.partner = %(user)s and (a.name = %(asset)s or a.live_video = %(asset)s)
				and a.trashed = 0 and a.archived = 0 and a.locked = 0
			limit 1""",
			params,
		)
	)


def _locked_gate(row, user: str) -> None:
	"""Locked-folder items exist only for their owner, and only while the folder is unlocked."""
	from cloudy_lens import locked

	if row.locked and (row.owner_user != user or not locked.is_unlocked(user)):
		raise ApiError(404, "not_found", "Not found")


def readable_asset(asset_id: str, user: str):
	"""An asset the user may see: their own, one in an album shared with them, or one of a library
	shared with them; otherwise 404."""
	rows = frappe.db.sql(
		f"select {ASSET_FIELDS} from `tabLens Asset` where name = %s", asset_id, as_dict=True
	)
	if not rows or (rows[0].owner_user != user and not _shared_with(asset_id, user)):
		raise ApiError(404, "not_found", "Not found")
	_locked_gate(rows[0], user)
	return rows[0]


def asset(asset_id: str, user: str, lock: bool = False):
	"""The caller's own asset or 404 (changes are for owners only)."""
	rows = frappe.db.sql(
		f"select {ASSET_FIELDS} from `tabLens Asset` where name = %s and owner_user = %s"
		+ (" for update" if lock else ""),
		(asset_id, user),
		as_dict=True,
	)
	if not rows:
		raise ApiError(404, "not_found", "Not found")
	_locked_gate(rows[0], user)
	return rows[0]


def _media_items(blobs: set[str]) -> dict[str, dict]:
	if not blobs:
		return {}
	rows = frappe.get_all(
		"Cloudy Media Item",
		filters={"name": ["in", list(blobs)]},
		fields=[
			"name",
			"object_key",
			"state",
			"variants",
			"latitude",
			"longitude",
			"place_name",
			"place_region",
			"place_country",
			"thumbhash",
		],
	)
	return {r.name: r for r in rows}


def views(rows: list, user: str) -> list[dict]:
	from cloudy_lens import geo, stacks

	items = _media_items({r.blob for r in rows if r.blob})
	live_motion = geo.motion_links(user, rows)
	stacked = stacks.summaries({r.stack for r in rows if r.get("stack") and r.owner_user == user})
	scope = media.link_scope() if rows else None
	out = []
	for r in rows:
		links = media.links(user, items.get(r.blob), r.ref, scope)
		out.append(
			{
				"id": r.name,
				"kind": r.kind,
				"filename": r.filename,
				"content_type": r.content_type,
				"size": cint(r.size),
				"taken_at": r.taken_at,
				"width": cint(r.width),
				"height": cint(r.height),
				"duration": flt(r.duration),
				# Favorite, archive and trash are the owner's own; album members do not see them.
				"favorite": bool(r.favorite) and r.owner_user == user,
				"archived": bool(r.archived) and r.owner_user == user,
				"trashed": bool(r.trashed),
				"trashed_at": r.trashed_at,
				"processing": r.media_state or "pending",
				"live": bool(r.live_video),
				"mine": r.owner_user == user,
				"thumb": links.get("thumb"),
				# Gallery tile in the picture's own proportions (the square thumb until it is made).
				"tile": links.get("tile"),
				"preview": links.get("preview"),
				# ThumbHash of the tile: the blurred placeholder painted until the tile arrives (only with a
				# picture this caller may see, like the links).
				"thumbhash": (items.get(r.blob) or {}).get("thumbhash") if links else None,
				# Hover preview: a video's own motion.mp4, or a Live Photo's motion part's.
				"motion": live_motion.get(r.name) or (links.get("motion") if r.kind == "video" else None),
				# The owner's stack: id, item count and cover (the timeline shows the cover only).
				"stack": stacked.get(r.get("stack")),
				# The place's name for the day line (design 10); only the owner sees where their items were.
				"place": _place(r, items.get(r.blob)) if r.owner_user == user else None,
			}
		)
	from cloudy_core.storage import places

	places.localize([v["place"] for v in out])  # one query for the page
	for v in out:
		v["place"] = v["place"]["name"] if v["place"] else None
	return out


def _place(r, m) -> dict | None:
	from cloudy_lens import geo

	place = geo.location(r, m)["place"]
	return dict(place) if place else None


def detail(a, user: str) -> dict:
	from cloudy_lens import geo

	view = views([a], user)[0]
	m = media.item(a.blob) if a.blob else None
	where = geo.location(a, m)
	if where["place"]:
		from cloudy_core.storage import places

		p = where["place"] = dict(where["place"])
		p["key"] = places.place_key(p["country"], p["region"], p["name"])  # links to the map filter
		places.localize([p])
	view["metadata"] = {
		"camera_make": m.camera_make if m else None,
		"camera_model": m.camera_model if m else None,
		"lens_model": m.lens_model if m else None,
		"latitude": where["latitude"],
		"longitude": where["longitude"],
		"location_source": where["location_source"],
		"file_location": where["file_location"],
		"taken_offset": m.taken_offset if m else None,
		"date_source": a.taken_source,
		# Offline gazetteer (no coordinates leave the server); the country is a code, named by the client.
		"place": where["place"],
	}
	view["albums"] = frappe.db.sql(
		"""select al.name as id, al.title from `tabLens Album Item` i
		join `tabLens Album` al on al.name = i.album where i.asset = %(asset)s
			and (al.owner_user = %(user)s or exists (select 1 from `tabLens Album Share` sh
				where sh.album = al.name and sh.user = %(user)s))
		order by al.title""",
		{"asset": a.name, "user": user},
		as_dict=True,
	)
	view["mine"] = a.owner_user == user
	view["owner_name"] = None if view["mine"] else frappe.db.get_value("User", a.owner_user, "full_name")
	view["uploaded_at"] = a.creation
	extra = frappe.db.get_value("Lens Asset", a.name, ["description", "folder"], as_dict=True) or {}
	view["description"] = (extra.get("description") or "") if view["mine"] else None
	view["folder"] = extra.get("folder") if view["mine"] else None
	if view["mine"] and a.kind in ("photo", "video"):
		from cloudy_lens import ocr

		view["text"] = ocr.text_of(user, a.name)  # lines read in the picture or video frame (owner only)
	if view["mine"] and a.kind == "video":
		from cloudy_lens import sources

		view["video_source"] = sources.view_of(a.name)
	view["live_video"] = a.live_video or None
	# Videos: "original" plays as stored; otherwise a converted copy is "pending"/"processing", "ready"
	# (link in `play`), "failed" or "skipped" (too long), and the original is the fallback.
	view["playback"] = (m.playback or None) if m and a.kind == "video" else None
	view["play"] = media.links(user, m, a.ref).get("play") if view["playback"] == "ready" else None
	return view


def create_asset(
	user: str, ref, taken_hint=None, album: str | None = None, extra: dict | None = None
) -> tuple[str, bool]:
	"""The asset for a committed reference, or the existing one for the same content (duplicate=True).
	`extra` carries imported state: source, favorite, archived, hidden."""
	extra = extra or {}
	existing = frappe.db.get_value("Lens Asset", {"owner_user": user, "blob": ref.blob}, "name")
	if existing:
		if extra.get("source") and not frappe.db.get_value("Lens Asset", existing, "source"):
			frappe.db.set_value("Lens Asset", existing, "source", extra["source"], update_modified=False)
		if extra.get("origin") and not frappe.db.get_value("Lens Asset", existing, "origin"):
			frappe.db.set_value("Lens Asset", existing, "origin", extra["origin"], update_modified=False)
		from cloudy_core.storage import engine

		from cloudy_lens import devicesync

		engine.drop_ref(user, ref.name)  # nothing new to keep: the same bytes are already in the library
		devicesync.asset_arrived(
			user, existing, extra.get("source"), frappe.db.get_value("Lens Asset", existing, "sha256")
		)
		return existing, True
	kind = "video" if media.kind_of(ref.content_type) == "video" else "photo"
	m = media.item(ref.blob) or {}
	taken, source = (m.get("taken_at"), "metadata") if m.get("taken_at") else (taken_hint, "file")
	if not taken:
		taken, source = now_datetime(), "upload"
	name = str(uuid.uuid7())
	frappe.get_doc(
		{
			"doctype": "Lens Asset",
			"name": name,
			"owner_user": user,
			"ref": ref.name,
			"blob": ref.blob,
			"filename": ref.filename,
			"content_type": ref.content_type,
			"kind": kind,
			"size": cint(ref.size),
			"sha256": frappe.db.get_value("Cloudy Blob", ref.blob, "sha256"),
			"taken_at": taken,
			"taken_source": source,
			"width": cint(m.get("width")),
			"height": cint(m.get("height")),
			"duration": flt(m.get("duration")),
			"phash": m.get("phash"),
			"media_state": {"ready": "ready", "failed": "failed"}.get(m.get("state"), "pending"),
			"source": extra.get("source"),
			"favorite": int(bool(extra.get("favorite"))),
			"archived": int(bool(extra.get("archived"))),
			"hidden": int(bool(extra.get("hidden"))),
			"folder": extra.get("folder"),
			"origin": extra.get("origin"),
		}
	).db_insert()
	sync_facts(names=[name])
	from cloudy_lens import devicesync

	devicesync.asset_arrived(
		user, name, extra.get("source"), frappe.db.get_value("Lens Asset", name, "sha256")
	)
	if m.get("state") == "ready":
		# Known bytes (a re-upload or re-import): media processing will not report again, so start the
		# steps that follow it now, as on_media_ready does.
		from cloudy_lens import clip, faces, ocr

		faces.on_asset_ready(name)
		clip.on_asset_ready(name)
		ocr.on_asset_ready(name)
	if album:
		_add_to_album(album, user, [name])
	placement.relocate_assets([name])  # placed by the upload's hint; the file's own date may differ
	return name, False


def clean_folder(value) -> str | None:
	"""The folder a browser reported for a file (its relative path without the name): kept as the
	owner's own label, never interpreted as a path on the server."""
	parts = [
		p.strip() for p in str(value or "").replace("\\", "/").split("/") if p.strip() not in ("", ".", "..")
	]
	return "/".join(parts)[:255] or None


def on_upload_committed(upload_id: str, ref, user: str, app: str) -> None:
	"""Core hook: a finished Lens upload becomes an asset (in the commit transaction)."""
	if app != "lens":
		return
	up = frappe.db.get_value(
		"Lens Upload",
		upload_id,
		[
			"name",
			"taken_hint",
			"album",
			"result_asset",
			"source",
			"favorite",
			"archived",
			"hidden",
			"folder",
			"origin",
		],
		as_dict=True,
		for_update=True,
	)
	if not up or up.result_asset:
		return
	album = up.album if up.album and _can_add(up.album, user) else None  # access may have changed meanwhile
	extra = {
		"source": up.source,
		"favorite": up.favorite,
		"archived": up.archived,
		"hidden": up.hidden,
		"folder": up.folder,
		"origin": up.origin,
	}
	if up.source and frappe.db.exists("Cloudy Media Item", ref.blob):
		media.deprioritise(ref.blob)
	asset_id, duplicate = create_asset(user, ref, up.taken_hint, album, extra)
	frappe.db.set_value(
		"Lens Upload",
		upload_id,
		{"result_asset": asset_id, "duplicate": int(duplicate)},
		update_modified=False,
	)


def on_media_ready(blob: str, item: dict) -> None:
	"""Core hook: copy processing results onto the assets of this Blob (ordering needs them indexed)."""
	assets = frappe.get_all("Lens Asset", filters={"blob": blob}, fields=["name", "taken_source"])
	sync_facts(blobs=[blob])
	for a in assets:
		values = {"media_state": "ready" if item.get("state") == "ready" else "failed"}
		if item.get("state") == "ready":
			values.update(
				width=cint(item.get("width")),
				height=cint(item.get("height")),
				duration=flt(item.get("duration")),
				phash=item.get("phash"),
			)
			if item.get("taken_at"):
				values.update(taken_at=item["taken_at"], taken_source="metadata")
		frappe.db.set_value("Lens Asset", a.name, values, update_modified=False)
		if values.get("taken_at"):
			placement.relocate_assets([a.name])
		if values["media_state"] == "ready":
			from cloudy_lens import clip, faces, ocr

			faces.on_asset_ready(a.name)
			clip.on_asset_ready(a.name)
			ocr.on_asset_ready(a.name)


def on_media_places(blobs: list[str]) -> None:
	"""Core hook: place names were assigned to these Blobs (nothing else changed)."""
	sync_facts(blobs=blobs)


def sync_facts(
	names: list[str] | None = None, blobs: list[str] | None = None, user: str | None = None
) -> None:
	"""Copy the effective place (a correction wins over the file) and the camera onto the assets, so
	that Explore, the places directory, filters and search read them without a join (D-098)."""
	from cloudy_lens import discover, geo

	ids = names or blobs
	if not ids and not user:
		return
	cond = "a.owner_user = %(user)s" if user else "a.name in %(ids)s" if names else "a.`blob` in %(ids)s"
	frappe.db.sql(
		f"""update {geo.FROM} set a.loc_known = {geo.LOCATED}, a.loc_country = nullif({geo.COUNTRY}, ''),
			a.loc_region = nullif({geo.REGION}, ''), a.loc_name = nullif({geo.NAME}, ''),
			a.cam_make = nullif(m.camera_make, ''), a.cam_model = nullif(m.camera_model, ''),
			a.cam_lens = nullif(m.lens_model, '')
		where {cond}""",
		{"ids": tuple(ids or ()), "user": user},
	)
	if user:
		discover.changed(user)
		return
	for (owner,) in frappe.db.sql(
		f"select distinct a.owner_user from `tabLens Asset` a where {cond}", {"ids": tuple(ids)}
	):
		discover.changed(owner)


# --- listing ---------------------------------------------------------------------------------------------


def _scope(view: str, user: str, album: str | None) -> tuple[str, dict]:
	params = {"user": user}
	if view == "person":  # `album` carries the person: their photos and videos, archived ones included
		from cloudy_lens import faces

		faces._person(user, album or "")
		params["person"] = album
		return (
			"a.owner_user = %(user)s and a.hidden = 0 and a.locked = 0 and a.trashed = 0 and a.name in "
			"(select asset from `tabLens Face` where person = %(person)s)",
			params,
		)
	if view == "place":  # `album` carries the place key of the places directory: "country|region|name"
		parts = (album or "").split("|")
		if len(parts) != 3 or not parts[2]:
			raise ApiError(
				400, "validation_error", "Invalid request", errors=[{"field": "place", "message": "invalid"}]
			)
		# The place as the directory counts it (outside the archive), from the asset's own copy (D-098).
		where = (
			"a.owner_user = %(user)s and a.hidden = 0 and a.locked = 0 and a.trashed = 0 and a.archived = 0"
			" and a.stack_hidden = 0 and a.loc_known = 1 and a.loc_name = %(city)s"
		)
		params["city"] = parts[2]
		for key, value in (("country", parts[0]), ("region", parts[1])):
			if value:
				params[key] = value
				where += f" and a.loc_{key} = %({key})s"
			else:
				where += f" and a.loc_{key} is null"
		return where, params
	if view == "locked":  # the locked folder: only with this session's unlock (fails closed here)
		from cloudy_lens import locked

		locked.require_unlocked(user)
		return "a.owner_user = %(user)s and a.hidden = 0 and a.locked = 1 and a.trashed = 0", params
	if view == "partner":  # `album` carries the partnership; its library owner must share with `user`
		from cloudy_lens import partners

		params["user"] = partners.resolve(user, album or "")
		return (
			"a.owner_user = %(user)s and a.hidden = 0 and a.locked = 0 and a.trashed = 0 and a.archived = 0"
			" and a.stack_hidden = 0",
			params,
		)
	if view == "day":  # `album` carries YYYY-MM-DD: one folder of Folders (the timeline of that day)
		start = _day(album)
		params.update(day_start=start, day_end=start + dt.timedelta(days=1))
		where = (
			"a.trashed = 0 and a.archived = 0 and a.stack_hidden = 0"
			" and a.taken_at >= %(day_start)s and a.taken_at < %(day_end)s"
		)
	elif view == "timeline":  # stacks: the cover stands for its members
		where = "a.trashed = 0 and a.archived = 0 and a.stack_hidden = 0"
	elif view == "favorites":
		where = "a.trashed = 0 and a.favorite = 1"
	elif view == "archive":
		where = "a.trashed = 0 and a.archived = 1 and a.stack_hidden = 0"
	elif view == "trash":
		where = "a.trashed = 1"
	elif view == "album":
		album_access(album, user)  # owners and the people it is shared with; items may have several owners
		params["album"] = album
		return (
			"a.hidden = 0 and a.locked = 0 and a.trashed = 0 and a.name in (select asset from `tabLens Album Item` where album = %(album)s)",
			params,
		)
	else:
		raise ApiError(
			400, "validation_error", "Invalid request", errors=[{"field": "view", "message": "unknown view"}]
		)
	# Motion parts of Live Photos travel with their photo and are never listed on their own.
	return "a.owner_user = %(user)s and a.hidden = 0 and a.locked = 0 and " + where, params


def buckets(view: str, user: str, album: str | None = None) -> list[dict]:
	"""Months with their asset counts, newest first: enough for the client to lay out the whole
	timeline (and its scrubber) before loading any month."""
	where, params = _scope(view, user, album)
	order = "trashed_at" if view == "trash" else "taken_at"
	rows = frappe.db.sql(
		f"""select date_format(a.{order}, '%%Y-%%m') as month, count(*) as count
		from `tabLens Asset` a where {where} group by month order by month desc""",
		params,
		as_dict=True,
	)
	return [{"month": r.month, "count": cint(r.count)} for r in rows if r.month]


def month_assets(view: str, user: str, month: str, album: str | None = None) -> list:
	where, params = _scope(view, user, album)
	start = dt.datetime.strptime(month + "-01", "%Y-%m-%d")
	end = (start + dt.timedelta(days=32)).replace(day=1)
	order = "trashed_at" if view == "trash" else "taken_at"
	params.update(start=start, end=end)
	return frappe.db.sql(
		f"""select {ASSET_FIELDS} from `tabLens Asset` a where {where}
		and a.{order} >= %(start)s and a.{order} < %(end)s
		order by a.{order} desc, a.name desc limit 5000""",
		params,
		as_dict=True,
	)


# --- folders (Folders: the library by year, month and day of capture, as files are placed on disk) -------

FOLDER_LEVELS = {0: ("%%Y", 4), 1: ("%%Y-%%m", 7), 2: ("%%Y-%%m-%%d", 10)}


def _day(value: str | None) -> dt.datetime:
	try:
		return dt.datetime.strptime(value or "", "%Y-%m-%d")
	except ValueError:
		raise ApiError(
			400, "validation_error", "Invalid request", errors=[{"field": "day", "message": "invalid"}]
		) from None


def folders(user: str, parent: str = "", order: str = "desc") -> list[dict]:
	"""The folders below `parent` ("" for years, "YYYY" for months, "YYYY-MM" for days): each with its
	item count and a cover (the newest item, or the oldest when sorted oldest first). The same items as
	the timeline (no locked, archived, trashed or hidden item; a stack counts once)."""
	level = {0: 0, 4: 1, 7: 2}.get(len(parent))
	if level is None:
		raise ApiError(404, "not_found", "Not found")
	fmt, _ = FOLDER_LEVELS[level]
	where, params = _scope("timeline", user, None)
	if parent:
		start = dt.datetime.strptime(parent + ("-01-01" if level == 1 else "-01"), "%Y-%m-%d")
		end = (
			start.replace(year=start.year + 1)
			if level == 1
			else (start + dt.timedelta(days=32)).replace(day=1)
		)
		where += " and a.taken_at >= %(start)s and a.taken_at < %(end)s"
		params.update(start=start, end=end)
	direction = "asc" if order == "asc" else "desc"
	rows = frappe.db.sql(
		f"""select date_format(a.taken_at, '{fmt}') as folder_key, count(*) as count,
			substring_index(group_concat(a.name order by a.taken_at {direction}, a.name {direction}), ',', 1) as cover
		from `tabLens Asset` a where {where} and a.taken_at is not null
		group by folder_key order by folder_key {direction}""",
		params,
		as_dict=True,
	)
	covers = {}
	names = [r.cover for r in rows if r.cover]
	if names:
		covers = {
			v["id"]: v
			for v in views(
				frappe.db.sql(
					f"select {ASSET_FIELDS} from `tabLens Asset` a where a.name in %(names)s",
					{"names": tuple(names)},
					as_dict=True,
				),
				user,
			)
		}
	return [{"folder": r.folder_key, "count": cint(r.count), "cover": covers.get(r.cover)} for r in rows]


def folder_items(user: str, day: str, order: str = "desc", after: str = "", limit: int = 200) -> dict:
	"""One day's items, a page at a time (keyset: the last item's id; stable under inserts)."""
	start = _day(day)
	where, params = _scope("day", user, day)
	direction, cmp = ("asc", ">") if order == "asc" else ("desc", "<")
	limit = max(1, min(cint(limit) or 200, 500))
	if after:
		pivot = frappe.db.sql(
			f"select a.taken_at, a.name from `tabLens Asset` a where a.name = %(after)s and {where}",
			{**params, "after": after},
		)
		if not pivot:
			raise ApiError(
				400, "validation_error", "Invalid request", errors=[{"field": "after", "message": "invalid"}]
			)
		where += f" and (a.taken_at, a.name) {cmp} (%(p_at)s, %(p_name)s)"
		params.update(p_at=pivot[0][0], p_name=pivot[0][1])
	rows = frappe.db.sql(
		f"""select {ASSET_FIELDS} from `tabLens Asset` a where {where}
		order by a.taken_at {direction}, a.name {direction} limit %(limit)s""",
		{**params, "limit": limit + 1},
		as_dict=True,
	)
	more = len(rows) > limit
	rows = rows[:limit]
	return {
		"day": start.strftime("%Y-%m-%d"),
		"items": views(rows, user),
		"next": rows[-1].name if more else None,
	}


# --- changes ---------------------------------------------------------------------------------------------


def apply(user: str, ids: list[str], action: str) -> int:
	"""Bulk changes on the caller's assets; returns how many changed."""
	if not ids:
		return 0
	usage_changed(user)  # trash, restore and deletion move bytes between the storage split's parts
	rows = frappe.db.sql(
		f"select {ASSET_FIELDS} from `tabLens Asset` where owner_user = %s and name in %s for update",
		(user, tuple(ids)),
		as_dict=True,
	)
	# A permanent deletion sent again (its answer was lost) finds some items already gone: they count as done,
	# so the retry succeeds. Other actions still need every item (an item that is not the caller's is not found).
	if len(rows) != len(set(ids)) and action != "delete":
		raise ApiError(404, "not_found", "Not found")
	for a in rows:
		_locked_gate(a, user)
		# Locked items leave the folder only through it: moved out, or deleted forever (locked.delete).
		if a.locked and action != "delete":
			raise ApiError(409, "locked_folder_item", "Move the item out of the locked folder first")
	from cloudy_lens import discover

	discover.changed(user)  # visibility, favourites or archive change what Explore and the filters show
	now = now_datetime()
	changed = 0
	for a in rows:
		values = {
			"favorite": {"favorite": 1},
			"unfavorite": {"favorite": 0},
			"archive": {"archived": 1},
			"unarchive": {"archived": 0},
			"trash": {"trashed": 1, "trashed_at": now},
			"restore": {"trashed": 0, "trashed_at": None},
		}.get(action)
		if action == "delete":
			if not a.trashed:
				raise ApiError(409, "not_in_trash", "Move items to the trash before deleting them forever")
			_purge(a, release=True)  # the owner confirmed it, or the trash's retention ran out
			if a.live_video:
				motion = frappe.db.sql(
					f"select {ASSET_FIELDS} from `tabLens Asset` where name = %s and owner_user = %s for update",
					(a.live_video, user),
					as_dict=True,
				)
				if motion:
					_purge(motion[0], release=True)
			changed += 1
			continue
		if values is None:
			raise ApiError(
				400,
				"validation_error",
				"Invalid request",
				errors=[{"field": "action", "message": "unknown action"}],
			)
		if action in ("trash",) and a.trashed:
			continue
		if action == "restore" and not a.trashed:
			continue
		frappe.db.set_value("Lens Asset", a.name, values)
		if a.live_video:
			frappe.db.set_value("Lens Asset", {"name": a.live_video, "owner_user": user}, values)
		changed += 1
	if action in ("trash", "restore", "delete") and changed:
		from cloudy_lens import dupes, faces, stacks

		stacks.normalize_for([a.name for a in rows])  # a trashed cover hands over to another member
		if action != "delete":  # people's pictures follow their photos (deletion: faces.forget_assets)
			faces.assets_changed(user, [a.name for a in rows] + [a.live_video for a in rows if a.live_video])
		dupes.schedule(user)  # duplicate groups follow the trash
	return changed


def _purge(a, release: bool = False) -> None:
	"""Remove an asset and everything derived from it. `release`: a permanent deletion of the owner
	(Core frees the storage now and deletes the bytes at once, D-150); account deletion keeps Core's
	grace period."""
	from cloudy_core import links
	from cloudy_core.storage import engine

	links.revoke_for_target("lens_asset", a.name, "deleted")
	from cloudy_lens import discover

	discover.changed(a.owner_user)
	for album in frappe.get_all("Lens Album", filters={"cover_asset": a.name}, pluck="name"):
		frappe.db.set_value("Lens Album", album, "cover_asset", None, update_modified=False)
	frappe.db.delete("Lens Album Item", {"asset": a.name})
	from cloudy_lens import faces

	# Workers report results under this row lock (faces.report): taking it first means a late detection
	# either lands before the faces are removed or finds the asset gone.
	frappe.db.sql("select name from `tabLens Asset` where name = %s for update", a.name)
	faces.forget_assets([a.name])
	from cloudy_lens import clip, dupes, ocr

	clip.forget_assets([a.name])
	dupes.forget_assets([a.name])
	ocr.forget_assets([a.name])
	from cloudy_lens import devicesync, organize

	devicesync.on_assets_purged([a.name])
	organize.on_assets_purged([a.name])
	frappe.db.delete("Lens Asset", {"name": a.name})
	if a.get("stack"):
		from cloudy_lens import stacks

		stacks.normalize(a.stack)
	engine.drop_ref(a.owner_user, a.ref, release=release)  # the Blob goes once no app references it


def empty_trash(user: str, limit: int | None = None) -> tuple[int, int]:
	"""Deletes the trash for good; returns (deleted, remaining). Clients that empty step by step (the iPhone
	app, N-033) get at most PURGE_BATCH per request: each item also clears faces, search vectors, duplicates
	and text, so 250 at once outlasted the browser (Production 2026-12-17). One step per library at a time."""
	lock = f"cloudy-lens-purge:{user}"[:64]
	if not frappe.db.sql("select get_lock(%s, 60)", lock)[0][0]:
		frappe.throw("busy", frappe.ValidationError)
	try:
		filters = {"owner_user": user, "trashed": 1, "hidden": 0, "locked": 0}
		ids = frappe.get_all(
			"Lens Asset",
			filters=filters,
			pluck="name",
			limit=min(limit or PURGE_BATCH, PURGE_BATCH),
			order_by="name",
		)
		apply(user, ids, "delete")  # takes Live Photo motion parts along
		remaining = frappe.db.count("Lens Asset", filters)
	finally:
		frappe.db.sql("select release_lock(%s)", lock)
	if not remaining:
		for name in frappe.get_all("Lens Asset", filters={"owner_user": user, "trashed": 1}, pluck="name"):
			apply(user, [name], "delete")  # motion parts whose photo is gone
	return len(ids), remaining


# --- emptying the trash in the background ---------------------------------------------------------------------------
# "Empty trash" records a request: the items in the trash at that moment (restored ones stay, later ones wait for the
# next request). A background job deletes them PURGE_BATCH at a time, committing each batch, for PURGE_SECONDS per
# run; the scheduler resumes unfinished requests every 10 minutes, so a restart or a deploy never loses one.
PURGE_PARENT = "__cloudy_lens_purge"  # Frappe defaults: one key per library, value {"at", "total"}
PURGE_BATCH = 25
PURGE_SECONDS = 10 * 60


def _purge_request(user: str) -> dict | None:
	raw = frappe.db.sql(
		"select defvalue from `tabDefaultValue` where parent = %s and defkey = %s", (PURGE_PARENT, user)
	)
	return json.loads(raw[0][0]) if raw and raw[0][0] else None


def _purge_filter(at: str) -> str:
	return "owner_user = %(user)s and trashed = 1 and (trashed_at is null or trashed_at <= %(at)s)"


def _purge_left(user: str, at: str) -> int:
	return frappe.db.sql(
		f"select count(*) from `tabLens Asset` where {_purge_filter(at)} and hidden = 0 and locked = 0",
		{"user": user, "at": at},
	)[0][0]


def request_empty_trash(user: str) -> dict:
	"""The owner empties the trash: everything in it now is deleted for good in the background."""
	if not _purge_request(user):
		at = str(now_datetime())
		total = _purge_left(user, at)
		frappe.db.sql("delete from `tabDefaultValue` where parent = %s and defkey = %s", (PURGE_PARENT, user))
		frappe.get_doc(
			{
				"doctype": "DefaultValue",
				"parent": PURGE_PARENT,
				"parenttype": "__default",
				"parentfield": "system_defaults",
				"defkey": user,
				"defvalue": json.dumps({"at": at, "total": total}),
			}
		).db_insert()
		frappe.logger("cloudy").info(f"lens_purge_requested items={total}")
	_schedule_purge(user)
	return trash_status(user)


def trash_status(user: str) -> dict:
	"""Progress of a permanent deletion in the background (`deleting` false when none is running)."""
	req = _purge_request(user)
	in_trash = frappe.db.count("Lens Asset", {"owner_user": user, "trashed": 1, "hidden": 0, "locked": 0})
	if not req:
		return {"deleting": False, "remaining": 0, "total": 0, "in_trash": in_trash}
	left = _purge_left(user, req["at"])
	return {"deleting": True, "remaining": left, "total": max(req["total"], left), "in_trash": in_trash}


def _schedule_purge(user: str) -> None:
	from cloudy_core import jobs

	jobs.enqueue_once(
		"cloudy_lens.lens.purge_trash",
		f"cloudy-lens-purge-{user}",
		queue="long",
		enqueue_after_commit=True,
		user=user,
	)


def purge_trash(user: str) -> None:
	"""Background job: delete the requested trash in committed batches, for PURGE_SECONDS at most."""
	lock = f"cloudy-lens-purge:{user}"[:64]
	if not frappe.db.sql("select get_lock(%s, 5)", lock)[0][0]:
		return  # a step or another run is working on this library: the scheduler comes back
	try:
		started, deleted = time.monotonic(), 0
		while req := _purge_request(user):
			ids = [
				r[0]
				for r in frappe.db.sql(
					f"""select name from `tabLens Asset` where {_purge_filter(req["at"])} and hidden = 0 and locked = 0
					order by name limit {PURGE_BATCH}""",
					{"user": user, "at": req["at"]},
				)
			]
			if not ids:  # motion parts whose photo went earlier, then the request is done
				for (name,) in frappe.db.sql(
					f"select name from `tabLens Asset` where {_purge_filter(req['at'])} and hidden = 1 and locked = 0",
					{"user": user, "at": req["at"]},
				):
					apply(user, [name], "delete")
				frappe.db.sql(
					"delete from `tabDefaultValue` where parent = %s and defkey = %s", (PURGE_PARENT, user)
				)
				frappe.db.commit()
				frappe.logger("cloudy").info(f"lens_purge_done deleted={deleted}")
				break
			apply(user, ids, "delete")
			frappe.db.commit()  # each batch is kept: a stop, a restart or a deploy loses nothing
			deleted += len(ids)
			if time.monotonic() - started >= PURGE_SECONDS:
				left = _purge_left(user, req["at"])
				frappe.logger("cloudy").info(
					f"lens_purge_progress deleted={deleted} remaining={left} (resumed within 10 minutes)"
				)
				break
	finally:
		frappe.db.sql("select release_lock(%s)", lock)


def resume_purges() -> None:
	"""Scheduler (every 10 minutes): unfinished requests get a run (one job per library)."""
	for (user,) in frappe.db.sql("select defkey from `tabDefaultValue` where parent = %s", PURGE_PARENT):
		_schedule_purge(user)


def trashed_refs() -> str:
	"""Hook `cloudy_trashed_refs`: Lens references in the trash (Core's storage split)."""
	return "select ref from `tabLens Asset` where owner_user = %(user)s and trashed = 1 and ref is not null"


def logical_usage() -> tuple[str, str]:
	"""Hook `cloudy_logical_usage`: the size of every Lens item as the person sees it (trash included), before
	Core's deduplication. Live Photo motion parts are items of their own, so they are counted."""
	return "lens", "select coalesce(sum(size), 0) from `tabLens Asset` where owner_user = %(user)s"


def on_blob_merged(old: str, new: str, user: str) -> None:
	"""Hook `cloudy_blob_merged`: Core kept one copy of bytes stored twice (D-167). The assets stay (an exact
	duplicate shows in duplicate review); they now use the kept file and its thumbnails."""
	frappe.db.sql(
		"update `tabLens Asset` set `blob` = %s where `blob` = %s and owner_user = %s", (new, old, user)
	)


def purge_expired_trash() -> int:
	cutoff = add_days(now_datetime(), -TRASH_DAYS)
	rows = frappe.get_all(
		"Lens Asset",
		filters=[["trashed", "=", 1], ["trashed_at", "is", "set"], ["trashed_at", "<", cutoff]],
		fields=["name", "owner_user"],
		limit=2000,
	)
	for r in rows:
		if frappe.db.exists("Lens Asset", r.name):  # a motion part may have gone with its photo
			apply(r.owner_user, [r.name], "delete")
			frappe.db.commit()
	return len(rows)


def set_taken_at(user: str, asset_id: str, value: str) -> None:
	asset(asset_id, user, lock=True)
	try:
		taken = to_system(value)
	except Exception:
		raise ApiError(
			400,
			"validation_error",
			"Invalid request",
			errors=[{"field": "taken_at", "message": "is not a date"}],
		) from None
	frappe.db.set_value("Lens Asset", asset_id, {"taken_at": taken, "taken_source": "file"})
	placement.relocate_assets([asset_id])  # the file follows its date (library/<account>/<date>/)


# --- albums ----------------------------------------------------------------------------------------------


def album_of(album_id: str | None, user: str):
	row = frappe.db.get_value(
		"Lens Album",
		{"name": album_id or "", "owner_user": user},
		["name", "title", "cover_asset", "updated_at", "creation"],
		as_dict=True,
	)
	if not row:
		raise ApiError(404, "not_found", "Not found")
	return row


def album_access(album_id: str | None, user: str, need: str = "viewer"):
	"""The album with the caller's role ("owner", "contributor" or "viewer"), or 404 / 403."""
	row = frappe.db.get_value(
		"Lens Album", album_id or "", ["name", "title", "cover_asset", "owner_user"], as_dict=True
	)
	role = None
	if row:
		role = (
			"owner"
			if row.owner_user == user
			else frappe.db.get_value("Lens Album Share", {"album": row.name, "user": user}, "role")
		)
	if not role:
		raise ApiError(404, "not_found", "Not found")
	rank = {"viewer": 0, "contributor": 1, "owner": 2}
	if rank[role] < rank[need]:
		raise ApiError(403, "album_read_only", "You cannot change this album")
	row.role = role
	return row


def archive_rows(rows: list) -> list[tuple[str, str]]:
	"""(reference, file name) of visible assets and the motion parts of their Live Photos, in capture order.
	Locked Folder items are never part of an album or link ZIP (CLD-05)."""
	rows = sorted(
		(r for r in rows if not r.trashed and not r.hidden and not r.locked),
		key=lambda r: (str(r.taken_at or ""), r.name),
	)
	motion = {r.live_video for r in rows if r.live_video}
	parts = (
		dict(
			frappe.db.sql(
				"select name, ref from `tabLens Asset` where name in %s and trashed = 0 and locked = 0",
				(tuple(motion),),
			)
		)
		if motion
		else {}
	)
	names = (
		dict(frappe.db.sql("select name, filename from `tabLens Asset` where name in %s", (tuple(motion),)))
		if motion
		else {}
	)
	out = []
	for r in rows:
		out.append((r.ref, r.filename))
		if r.live_video and parts.get(r.live_video):
			out.append((parts[r.live_video], names.get(r.live_video) or r.filename + ".mov"))
	return out


def album_rows(album_id: str) -> list:
	return frappe.db.sql(
		f"""select {ASSET_FIELDS} from `tabLens Asset` where name in
		(select asset from `tabLens Album Item` where album = %s)""",
		album_id,
		as_dict=True,
	)


def archive_entries(user: str, ids: list[str], album: str | None) -> tuple[str, list[tuple[str, str]]]:
	"""Photos and videos `user` may see, for one ZIP download (an album, or a selection)."""
	if album:
		row = album_access(album, user)
		return row.title, archive_rows(album_rows(row.name))
	return "Lens", archive_rows([readable_asset(i, user) for i in dict.fromkeys(ids)])


def _can_add(album_id: str, user: str) -> bool:
	try:
		album_access(album_id, user, "contributor")
		return True
	except ApiError:
		return False


def shares(album_id: str, user: str) -> list[dict]:
	album_of(album_id, user)
	return frappe.db.sql(
		"""select sh.user as email, u.full_name as name, sh.role from `tabLens Album Share` sh
		join `tabUser` u on u.name = sh.user where sh.album = %s order by u.full_name""",
		album_id,
		as_dict=True,
	)


def share(album_id: str, user: str, email: str, role: str) -> None:
	"""Share an album with another Cloudy account that has Lens (or change their role)."""
	from cloudy_core import audit
	from cloudy_core.identity import accounts

	album_of(album_id, user)
	email = accounts.normalise_email(email)
	if email == user:
		raise ApiError(409, "share_self", "This is your own album")
	if (
		not accounts.user_exists(email)
		or not accounts.can_sign_in(email)
		or not accounts.access(email)["apps"].get("lens")
	):
		raise ApiError(404, "recipient_not_found", "No Cloudy account with Lens uses this address")
	existing = frappe.db.get_value("Lens Album Share", {"album": album_id, "user": email}, "name")
	if existing:
		frappe.db.set_value("Lens Album Share", existing, "role", role)
	else:
		frappe.get_doc(
			{"doctype": "Lens Album Share", "album": album_id, "user": email, "role": role, "added_by": user}
		).insert(ignore_permissions=True)
	audit.record("lens.album_shared", subject=email, album=album_id, role=role)
	if not existing:
		from cloudy_core.notifications import notify

		owner = frappe.db.get_value("User", user, "full_name") or user
		title = frappe.db.get_value("Lens Album", album_id, "title") or ""
		notify(email, "lens.album.shared", {"owner": owner, "album": title}, f"/lens/albums/{album_id}")


def unshare(album_id: str, user: str, email: str) -> None:
	"""Owners remove anyone; a recipient may leave. Links issued to them end at the next re-check."""
	from cloudy_core import audit

	row = frappe.db.get_value("Lens Album", album_id or "", "owner_user")
	if not row or (row != user and email != user):
		raise ApiError(404, "not_found", "Not found")
	frappe.db.delete("Lens Album Share", {"album": album_id, "user": email})
	audit.record("lens.album_unshared", subject=email, album=album_id)


def clean_title(value: str) -> str:
	title = " ".join((value or "").split())
	if not title or len(title) > 120:
		raise ApiError(
			400,
			"validation_error",
			"Invalid request",
			errors=[{"field": "title", "message": "1 to 120 characters"}],
		)
	return title


def albums(user: str) -> list[dict]:
	rows = frappe.db.sql(
		"""select al.name, al.title, al.cover_asset, al.updated_at, al.creation,
			count(a.name) as count, max(a.taken_at) as latest, min(a.taken_at) as earliest
		from `tabLens Album` al
		left join `tabLens Album Item` i on i.album = al.name
		left join `tabLens Asset` a on a.name = i.asset and a.trashed = 0
		where al.owner_user = %(user)s or al.name in (select album from `tabLens Album Share` where user = %(user)s)
		group by al.name order by coalesce(al.updated_at, al.creation) desc""",
		{"user": user},
		as_dict=True,
	)
	meta = {
		r.name: r
		for r in frappe.db.sql(
			"""select al.name, al.owner_user, u.full_name as owner_name,
				(select sh.role from `tabLens Album Share` sh where sh.album = al.name and sh.user = %(user)s) as role,
				(select count(*) from `tabLens Album Share` sh where sh.album = al.name) as shared_with
			from `tabLens Album` al join `tabUser` u on u.name = al.owner_user where al.name in %(ids)s""",
			{"user": user, "ids": tuple(r.name for r in rows) or ("",)},
			as_dict=True,
		)
	}
	# The owner sees who an album is shared with (design 14: "Partagé avec Sam"): the first two names.
	names: dict[str, list[str]] = {}
	owned = tuple(r.name for r in rows if meta[r.name].owner_user == user)
	if owned:
		for album, name in frappe.db.sql(
			"""select sh.album, coalesce(nullif(u.first_name, ''), u.full_name, u.name) from `tabLens Album Share` sh
			join `tabUser` u on u.name = sh.user where sh.album in %s order by sh.creation, sh.name""",
			(owned,),
		):
			names.setdefault(album, []).append(name)
	covers = {}
	for r in rows:
		cover = r.cover_asset or frappe.db.sql(
			"""select a.name from `tabLens Album Item` i join `tabLens Asset` a on a.name = i.asset
			where i.album = %s and a.trashed = 0 and a.hidden = 0 and a.locked = 0 order by a.taken_at desc limit 1""",
			r.name,
		)
		covers[r.name] = cover[0][0] if isinstance(cover, tuple | list) and cover else cover or None
	cover_rows = {  # covers of shared albums may belong to other members: readable through the share
		a.name: a
		for a in frappe.db.sql(
			f"select {ASSET_FIELDS} from `tabLens Asset` where name in %s and trashed = 0 and locked = 0",
			(tuple(v for v in covers.values() if v) or ("",),),
			as_dict=True,
		)
	}
	cover_views = {v["id"]: v for v in views(list(cover_rows.values()), user)}
	from cloudy_lens import devicesync

	synced = devicesync.sync_badge(list(owned))  # "Synced from iPhone" (owner only)
	from cloudy_lens import pins

	pinned = pins.positions(user)  # the person's pinned albums and their order (D-196)
	return [
		{
			"id": r.name,
			"title": r.title,
			"count": cint(r.count),
			"earliest": r.earliest,
			"latest": r.latest,
			"updated_at": r.updated_at or r.creation,
			"cover": cover_views.get(covers.get(r.name) or ""),
			"role": "owner" if meta[r.name].owner_user == user else meta[r.name].role,
			"owner_name": None if meta[r.name].owner_user == user else meta[r.name].owner_name,
			"shared_with": cint(meta[r.name].shared_with),
			"shared_names": names.get(r.name, [])[:2],
			"synced_from": synced.get(r.name, {}).get("devices", []),
			"smart": synced.get(r.name, {}).get("smart"),
			"pinned": pinned.get(r.name),
		}
		for r in rows
	]


def create_album(user: str, title: str, asset_ids: list[str]) -> str:
	name = str(uuid.uuid7())
	frappe.get_doc(
		{
			"doctype": "Lens Album",
			"name": name,
			"owner_user": user,
			"title": clean_title(title),
			"updated_at": now_datetime(),
		}
	).db_insert()
	if asset_ids:
		_add_to_album(name, user, asset_ids)
	return name


def _add_to_album(album_id: str, user: str, asset_ids: list[str]) -> int:
	album_access(album_id, user, "contributor")  # contributors add their own items (checked below)
	ids = list(dict.fromkeys(asset_ids))
	owned = (
		set(frappe.get_all("Lens Asset", filters={"owner_user": user, "name": ["in", ids]}, pluck="name"))
		if ids
		else set()
	)
	if len(owned) != len(ids):
		raise ApiError(404, "not_found", "Not found")
	present = set(
		frappe.get_all("Lens Album Item", filters={"album": album_id, "asset": ["in", ids]}, pluck="asset")
	)
	count = frappe.db.count("Lens Album Item", {"album": album_id})
	new = [i for i in ids if i not in present]
	if count + len(new) > ALBUM_LIMIT:
		raise ApiError(413, "album_full", "Albums hold at most 10,000 items", limit=ALBUM_LIMIT)
	now = now_datetime()
	for asset_id in new:
		frappe.get_doc(
			{
				"doctype": "Lens Album Item",
				"name": str(uuid.uuid7()),
				"album": album_id,
				"asset": asset_id,
				"added_at": now,
			}
		).db_insert()
	frappe.db.set_value("Lens Album", album_id, "updated_at", now, update_modified=False)
	return len(new)


def add_to_album(album_id: str, user: str, asset_ids: list[str]) -> int:
	"""A person adds items in Cloudy: they are manual items (album synchronization never removes them)."""
	from cloudy_lens import devicesync

	added = _add_to_album(album_id, user, asset_ids)
	devicesync.on_items_added(album_id, list(dict.fromkeys(asset_ids)))
	return added


def remove_from_album(album_id: str, user: str, asset_ids: list[str]) -> int:
	album = album_access(album_id, user, "contributor")
	if album.role != "owner":  # contributors take back only what they added
		foreign = frappe.db.count(
			"Lens Asset", {"name": ["in", list(set(asset_ids)) or [""]], "owner_user": ["!=", user]}
		)
		if foreign:
			raise ApiError(403, "album_read_only", "You cannot change this album")
	removed = 0
	from cloudy_lens import devicesync

	present = frappe.get_all(
		"Lens Album Item",
		filters={"album": album_id, "asset": ["in", list(set(asset_ids)) or [""]]},
		pluck="asset",
	)
	devicesync.on_items_removed(album_id, present)  # a synced album never adds them back
	for asset_id in set(asset_ids):
		removed += cint(frappe.db.delete("Lens Album Item", {"album": album_id, "asset": asset_id}) or 0)
	if album.cover_asset in asset_ids:
		frappe.db.set_value("Lens Album", album_id, "cover_asset", None, update_modified=False)
	frappe.db.set_value("Lens Album", album_id, "updated_at", now_datetime(), update_modified=False)
	return removed


def update_album(album_id: str, user: str, title: str | None, cover: str | None) -> None:
	album_of(album_id, user)
	values = {"updated_at": now_datetime()}
	if title is not None:
		values["title"] = clean_title(title)
		if values["title"] != frappe.db.get_value("Lens Album", album_id, "title"):
			from cloudy_lens import devicesync

			devicesync.on_album_renamed(album_id)
	if cover is not None:
		if not frappe.db.exists("Lens Album Item", {"album": album_id, "asset": cover}):
			raise ApiError(409, "not_in_album", "The cover must be in the album")
		values["cover_asset"] = cover
	frappe.db.set_value("Lens Album", album_id, values)


def delete_album(album_id: str, user: str) -> None:
	from cloudy_core import links

	album_of(album_id, user)
	links.revoke_for_target("lens_album", album_id, "deleted")
	from cloudy_lens import devicesync

	devicesync.on_album_deleted(album_id)
	from cloudy_lens import pins

	pins.forget_album(album_id)
	frappe.db.delete("Lens Album Item", {"album": album_id})
	frappe.db.delete("Lens Album Share", {"album": album_id})
	frappe.db.delete("Lens Album", {"name": album_id})


LARGE_PAGE = 120


def large_files(user: str, kind: str | None = None, offset: int = 0) -> dict:
	"""The library's largest items, largest first: what takes the most space (a Live Photo counts with its
	motion part). Served by an index on (owner, size)."""
	cond = "and a.kind = %(kind)s" if kind in ("photo", "video") else ""
	rows = frappe.db.sql(
		f"""select {", ".join("a." + f.strip() for f in ASSET_FIELDS.split(","))},
			a.size + coalesce(m.size, 0) as total
		from `tabLens Asset` a force index (lens_asset_size) left join `tabLens Asset` m on m.name = a.live_video
		where a.owner_user = %(user)s and a.trashed = 0 and a.hidden = 0 and a.locked = 0 {cond}
		order by a.size desc, a.name limit %(limit)s offset %(offset)s""",
		{"user": user, "kind": kind, "limit": LARGE_PAGE + 1, "offset": max(0, cint(offset))},
		as_dict=True,
	)
	more = len(rows) > LARGE_PAGE
	rows = rows[:LARGE_PAGE]
	totals = {r.name: cint(r.total) for r in rows}
	items = [{**v, "total_size": totals[v["id"]]} for v in views(rows, user)]
	summary = frappe.db.sql(
		"""select count(*), coalesce(sum(size), 0) from `tabLens Asset`
		where owner_user = %s and trashed = 0""",
		user,
	)[0]
	return {"items": items, "more": more, "count": cint(summary[0]), "bytes": cint(summary[1])}


def utilities(user: str) -> dict:
	"""Library utilities at a glance: groups to review, storage, items without a location, and the
	background work still to do for this library."""
	groups = {
		f"{r[0]}:{r[1]}": cint(r[2])
		for r in frappe.db.sql(
			"""select level, state, count(*) from `tabLens Duplicate Group` where owner_user = %s
			and state in ('open', 'skipped') group by level, state""",
			user,
		)
	}
	row = frappe.db.sql(
		"""select count(*), coalesce(sum(size), 0),
			sum(media_state = 'pending'), sum(faces_state in ('pending', 'processing')),
			sum(clip_state in ('pending', 'processing')), sum(dup_state = 'pending')
		from `tabLens Asset` where owner_user = %s and trashed = 0""",
		user,
	)[0]
	from cloudy_lens import geo

	return {
		"samples": _utility_samples(user),
		"duplicates": groups.get("duplicate:open", 0) + groups.get("duplicate:skipped", 0),
		"similar": groups.get("similar:open", 0) + groups.get("similar:skipped", 0),
		"items": cint(row[0]),
		"bytes": cint(row[1]),
		"unlocated": geo.unlocated_count(user),
		"unassigned_faces": cint(
			frappe.db.sql(
				"""select count(*) from `tabLens Face` f join `tabLens Asset` a on a.name = f.asset
				where f.owner_user = %s and f.person is null and f.rejected = 0 and a.trashed = 0 and a.hidden = 0 and a.locked = 0""",
				user,
			)[0][0]
		),
		"processing": {
			"media": cint(row[2]),
			"faces": cint(row[3]),
			"search": cint(row[4]),
			"duplicates": cint(row[5]),
		},
	}


def _utility_samples(user: str, per: int = 4) -> dict[str, list[str]]:
	"""A few thumbnails for each utility card (design 29): one item per duplicate or similar group, the
	largest items, the newest items without a location and items with faces nobody named yet."""
	from cloudy_lens import geo

	ids: dict[str, list[str]] = {}
	for level in ("duplicate", "similar"):
		seen: set[str] = set()
		picked: list[str] = []
		for name, group in frappe.db.sql(
			"""select a.name, a.dup_group from `tabLens Asset` a
			join `tabLens Duplicate Group` g on g.name = a.dup_group
			where g.owner_user = %s and g.level = %s and g.state in ('open', 'skipped')
				and a.trashed = 0 and a.hidden = 0 and a.locked = 0
			order by g.state = 'skipped', g.taken_at desc, a.taken_at limit 64""",
			(user, level),
		):
			if group not in seen and len(picked) < per:
				seen.add(group)
				picked.append(name)
		ids[level] = picked
	ids["large"] = frappe.db.sql_list(
		"""select name from `tabLens Asset` where owner_user = %s and trashed = 0 and hidden = 0 and locked = 0
		order by size desc limit %s""",
		(user, per),
	)
	ids["unlocated"] = frappe.db.sql_list(
		f"select a.name from {geo.FROM} where {geo.VISIBLE} and {geo.LOCATED} = 0 order by a.taken_at desc limit {per}",
		{"user": user},
	)
	ids["faces"] = frappe.db.sql_list(
		"""select a.name from `tabLens Face` f join `tabLens Asset` a on a.name = f.asset
		where f.owner_user = %s and f.person is null and f.rejected = 0 and a.trashed = 0 and a.hidden = 0 and a.locked = 0
		group by a.name order by max(a.taken_at) desc limit %s""",
		(user, per),
	)
	wanted = {i for v in ids.values() for i in v}
	if not wanted:
		return {k: [] for k in ids}
	rows = frappe.db.sql(
		f"select {ASSET_FIELDS} from `tabLens Asset` where name in %s and owner_user = %s",
		(tuple(wanted), user),
		as_dict=True,
	)
	thumbs = {v["id"]: v["thumb"] for v in views(rows, user)}
	return {k: [thumbs[i] for i in v if thumbs.get(i)] for k, v in ids.items()}


def counts(user: str) -> dict:
	"""Numbers beside the navigation (design: sidebar counts): each one uses the same rules as its page."""
	row = frappe.db.sql(
		"""select
			coalesce(sum(trashed = 0 and archived = 0 and stack_hidden = 0), 0),
			coalesce(sum(trashed = 0 and favorite = 1), 0),
			coalesce(sum(trashed = 0 and archived = 1 and stack_hidden = 0), 0),
			coalesce(sum(trashed = 1), 0),
			coalesce(sum(trashed = 0 and loc_known = 1), 0)
		from `tabLens Asset` where owner_user = %s and hidden = 0 and locked = 0""",
		user,
	)[0]
	people = frappe.db.sql(
		"""select count(distinct f.person) from `tabLens Face` f
		join `tabLens Person` p on p.name = f.person and p.hidden = 0
		join `tabLens Asset` a on a.name = f.asset and a.trashed = 0 and a.hidden = 0 and a.locked = 0
		where f.owner_user = %s and f.rejected = 0""",
		user,
	)[0][0]
	albums = frappe.db.sql(
		"""select count(*) from `tabLens Album` where owner_user = %(user)s
		or name in (select album from `tabLens Album Share` where user = %(user)s)""",
		{"user": user},
	)[0][0]
	sizes = frappe.db.sql(
		"""select
			coalesce(sum(case when trashed = 0 and (kind = 'photo' or hidden = 1) then size end), 0),
			coalesce(sum(case when trashed = 0 and kind = 'video' and hidden = 0 then size end), 0),
			coalesce(sum(case when trashed = 1 then size end), 0)
		from `tabLens Asset` where owner_user = %s""",
		user,
	)[0]
	review = frappe.db.sql(
		"""select count(*) from `tabLens Duplicate Group` where owner_user = %s and state = 'open'""", user
	)[0][0]
	return {
		"photos": cint(row[0]),
		"favorites": cint(row[1]),
		"archive": cint(row[2]),
		"trash": cint(row[3]),
		"located": cint(row[4]),
		"people": cint(people),
		"albums": cint(albums),
		"to_review": cint(review),
		# Bytes, for the storage page: photos with their Live Photo motion parts, videos, the trash.
		"photos_bytes": cint(sizes[0]),
		"videos_bytes": cint(sizes[1]),
		"trash_bytes": cint(sizes[2]),
	}


def iso(value) -> str | None:
	return to_iso(value) if value else None


def ref_readable(ref_id: str, user: str) -> bool:
	"""Core hook, checked for every download and thumbnail request: the owner, or someone an album
	holding the asset is shared with (so unsharing ends their links at the next re-check)."""
	row = frappe.db.get_value("Lens Asset", {"ref": ref_id}, ["name", "owner_user", "locked"], as_dict=True)
	if not row:
		return False
	if row.locked:
		from cloudy_lens import locked

		return row.owner_user == user and locked.is_unlocked(user)
	return row.owner_user == user or _shared_with(row.name, user)


# --- search, places, memories ------------------------------------------------------------------------


SEARCH_LIMIT = 200
SMART_LIMIT = 100  # best matches per page: relevance falls off quickly, and a smaller page answers sooner


def search(user: str, f: dict) -> dict:
	"""Filtered library listing in pages. With text, smart search (the default) ranks photos by what they
	show (clip.py), best match first, `offset` paging; `mode=metadata` matches the file name, camera, lens,
	place and people's names instead, newest first (`before` is the previous page's cursor). Places are a
	latitude/longitude box, a country or a place name."""
	from cloudy_lens import clip

	smart = None
	if f.get("q") and f.get("mode") != "metadata":
		indexed = clip.indexed(user)
		if not indexed:
			smart = "not_indexed"
		elif not clip.settings()["enabled"]:
			smart = "disabled"
		else:
			try:
				vector = clip.text_embedding(f["q"])
			except clip.Unavailable:
				smart = "unavailable"
			else:
				return _smart_search(user, f, vector)
	result = _metadata_search(user, f)
	result["mode"] = "metadata"
	if smart:
		result["smart"] = smart  # why smart search was not used (the client says so)
	return result


def _filters(user: str, f: dict) -> tuple[list[str], dict]:
	"""Conditions shared by both search modes (everything but the text)."""
	from cloudy_lens import geo

	where = ["a.owner_user = %(user)s", "a.hidden = 0 and a.locked = 0", "a.trashed = 0"]
	params: dict = {"user": user}
	if not f.get("archived"):
		where.append("a.archived = 0")
	if f.get("person"):
		params["person"] = f["person"]
		where.append(
			"a.name in (select asset from `tabLens Face` where person = %(person)s and owner_user = %(user)s)"
		)
	if f.get("country"):
		params["country"] = f["country"]
		where.append(f"{geo.COUNTRY} = %(country)s")
	if f.get("place"):
		params["place"] = f["place"]
		where.append(f"{geo.NAME} = %(place)s")
	if f.get("kind") in ("photo", "video"):
		where.append("a.kind = %(kind)s")
		params["kind"] = f["kind"]
	if f.get("favorite"):
		where.append("a.favorite = 1")
	if f.get("from"):
		where.append("a.taken_at >= %(from)s")
		params["from"] = f["from"]
	if f.get("to"):
		where.append("a.taken_at < date_add(%(to)s, interval 1 day)")
		params["to"] = f["to"]
	if f.get("location") == "with":
		where.append(f"{geo.LOCATED} = 1")
	elif f.get("location") == "without":
		where.append(f"{geo.LOCATED} = 0")
	if f.get("bbox"):
		south, west, north, east = f["bbox"]
		params.update(south=south, north=north, west=west, east=east)
		where.append(f"{geo.LOCATED} = 1 and {geo.LAT} between %(south)s and %(north)s")
		# A box crossing the antimeridian has west > east.
		where.append(
			f"{geo.LON} between %(west)s and %(east)s"
			if west <= east
			else f"({geo.LON} >= %(west)s or {geo.LON} <= %(east)s)"
		)
	return where, params


def _columns() -> str:
	return ", ".join(
		"a." + c.strip() if c.strip() != "`blob`" else "a.`blob`" for c in ASSET_FIELDS.split(",")
	)


def _smart_search(user: str, f: dict, vector: bytes) -> dict:
	"""Best matches first: cosine distance between the query and each photo's embedding, within the
	configured distance, with every other filter applied in the same statement."""
	from cloudy_lens import clip

	where, params = _filters(user, f)
	offset = min(cint(f.get("offset")), 10_000)
	params.update(
		vec=vector.hex(),
		model=clip.MODEL,
		limit=SMART_LIMIT + 1,
		offset=offset,
		max_distance=flt(clip.settings()["max_distance"]),
	)
	rows = frappe.db.sql(
		f"""select {_columns()}, vec_distance_cosine(c.embedding, unhex(%(vec)s)) as distance
		from `tabLens Asset` a join `{clip.TABLE}` c on c.asset = a.name
		left join `tabCloudy Media Item` m on m.name = a.`blob`
		where c.owner_user = %(user)s and c.model = %(model)s and {" and ".join(where)}
		having distance <= %(max_distance)s
		order by distance, a.name limit %(limit)s offset %(offset)s""",
		params,
		as_dict=True,
	)
	more = len(rows) > SMART_LIMIT
	rows = rows[:SMART_LIMIT]
	pending = cint(
		frappe.db.sql(
			"""select count(*) from `tabLens Asset` where owner_user = %s and hidden = 0 and locked = 0 and trashed = 0
			and clip_state in ('pending', 'processing')""",
			user,
		)[0][0]
	)
	return {
		"items": views(rows, user),
		"next": str(offset + SMART_LIMIT) if more else None,
		"mode": "smart",
		"pending": pending,  # photos not searchable by content yet
		"suggestions": _suggestions(user, f["q"]),
	}


def _suggestions(user: str, q: str) -> dict:
	"""People and places whose name matches the words: offered as precise filters next to the results.
	Places match their stored name or their name in the reader's language, and are shown in it."""
	from cloudy_core.storage import places as gazetteer

	from cloudy_lens import geo

	like = q.strip().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
	people = frappe.db.sql(
		"""select name as id, label from `tabLens Person` where owner_user = %s and hidden = 0
		and label like %s order by label limit 3""",
		(user, like),
		as_dict=True,
	)
	names, _ = gazetteer.stored_names(like)
	places = frappe.db.sql(
		f"""select {geo.NAME} as name, {geo.REGION} as region, {geo.COUNTRY} as country, count(*) as count
		from `tabLens Asset` a left join `tabCloudy Media Item` m on m.name = a.`blob`
		where a.owner_user = %(user)s and a.hidden = 0 and a.locked = 0 and a.trashed = 0
		and ({geo.NAME} like %(like)s or {geo.NAME} in %(names)s)
		group by 1, 2, 3 order by count(*) desc limit 3""",
		{"user": user, "like": like, "names": tuple(names) or ("",)},
		as_dict=True,
	)
	out = [{**p, "region": p.region or None, "count": cint(p.count)} for p in places]
	gazetteer.localize(out)  # filters use original_name/original_region (the stored names)
	return {"people": people, "places": out}


def _metadata_search(user: str, f: dict) -> dict:
	from cloudy_lens import geo

	where, params = _filters(user, f)
	params["limit"] = SEARCH_LIMIT + 1
	if f.get("q"):
		q = f["q"].strip().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
		params["q"] = f"%{q}%"
		# File name, camera, place, or the name of a person in the photo.
		where.append(
			"(a.filename like %(q)s or m.camera_make like %(q)s or m.camera_model like %(q)s or m.lens_model like %(q)s"
			f" or {geo.NAME} like %(q)s or {geo.REGION} like %(q)s"
			" or a.name in (select f.asset from `tabLens Face` f join `tabLens Person` p on p.name = f.person"
			" where p.owner_user = %(user)s and p.label like %(q)s))"
		)
	if f.get("before"):
		taken, _, name = f["before"].partition("|")
		params.update(b_taken=taken, b_name=name)
		where.append("(a.taken_at < %(b_taken)s or (a.taken_at = %(b_taken)s and a.name < %(b_name)s))")
	cols = _columns()
	rows = frappe.db.sql(
		f"""select {cols} from `tabLens Asset` a left join `tabCloudy Media Item` m on m.name = a.`blob`
		where {" and ".join(where)} order by a.taken_at desc, a.name desc limit %(limit)s""",
		params,
		as_dict=True,
	)
	more = len(rows) > SEARCH_LIMIT
	rows = rows[:SEARCH_LIMIT]
	cursor = f"{rows[-1].taken_at}|{rows[-1].name}" if more else None
	return {"items": views(rows, user), "next": cursor}


def memories(user: str, today=None) -> list[dict]:
	"""On this day: this calendar day (± 1 day) in earlier years, newest year first, a few per year."""
	from frappe.utils import getdate, nowdate

	today = getdate(today or nowdate())
	days = [add_days(today, d) for d in (-1, 0, 1)]
	rows = frappe.db.sql(
		f"""select {ASSET_FIELDS} from `tabLens Asset`
		where owner_user = %(user)s and hidden = 0 and locked = 0 and trashed = 0 and archived = 0
			and year(taken_at) < %(year)s and (month(taken_at), day(taken_at)) in %(days)s
		order by taken_at desc limit 2000""",
		{"user": user, "year": today.year, "days": tuple((d.month, d.day) for d in days)},
		as_dict=True,
	)
	years: dict[int, list] = {}
	for r in rows:
		bucket = years.setdefault(r.taken_at.year, [])
		if len(bucket) < 24:
			bucket.append(r)
	return [
		{"year": y, "years_ago": today.year - y, "items": views(items, user)}
		for y, items in sorted(years.items(), reverse=True)
	]


# --- account deletion (cloudy_core.account_deletion, hook `cloudy_account_purge`) -------------------------


def admin_summary(start) -> dict:
	"""Administration home: photos and videos kept, added this week, and added per day since `start`."""
	total, week = frappe.db.sql(
		"""select count(*), coalesce(sum(creation >= now() - interval 7 day), 0)
		from `tabLens Asset` where trashed = 0 and hidden = 0"""
	)[0]
	daily = frappe.db.sql(
		"select date(creation), count(*) from `tabLens Asset` where hidden = 0 and creation >= %s group by 1",
		start,
	)
	return {
		"id": "lens",
		"total": cint(total),
		"week": cint(week),
		"daily": {str(d): cint(n) for d, n in daily},
	}


def purge_account(user: str) -> None:
	"""Everything Lens holds for `user`: photos and videos (with faces, smart search, text and duplicate
	data, through _purge), albums and their shares, people, stacks, imports and uploads. Albums others
	shared with the user stay with their owners."""
	for album in frappe.get_all("Lens Album", filters={"owner_user": user}, pluck="name"):
		delete_album(album, user)
	frappe.db.delete("Lens Album Share", {"user": user})
	frappe.db.sql("update `tabLens Album Share` set added_by = null where added_by = %s", (user,))
	from cloudy_lens import locked, partners

	partners.forget_user(user)
	locked.forget_user(user)
	for a in frappe.get_all(
		"Lens Asset", filters={"owner_user": user}, fields=["name", "owner_user", "ref", "stack"]
	):
		if frappe.db.exists("Lens Asset", a.name):
			_purge(a)
	for doctype in ("Lens Face", "Lens Person", "Lens Stack", "Lens Duplicate Group"):
		frappe.db.delete(doctype, {"owner_user": user})
	from cloudy_lens import faces

	faces.forget_user(user)
	frappe.db.delete("Lens Upload", {"user": user})
	from cloudy_lens import devicesync, organize

	devicesync.forget_user(user)
	organize.forget_user(user)
	from cloudy_lens import pins

	pins.forget_user(user)
	frappe.db.delete("Lens Import", {"target_user": user})
	frappe.db.sql("update `tabLens Import` set created_by_user = null where created_by_user = %s", (user,))
