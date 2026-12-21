"""Share links for Lens (hook `cloudy_share_targets`): one photo or video, or an album. Visitors see
the pictures, their dates and sizes; never locations, place names, favorites or the owner's e-mail."""

from __future__ import annotations

import frappe
from cloudy_core.api.router import ApiError
from cloudy_core.storage import media

from cloudy_lens import lens

PAGE = 200


def _gone():
	return ApiError(410, "link_unavailable", "This link is no longer available")


def describe(owner: str, target_id: str) -> dict:
	if frappe.db.exists(
		"Lens Asset", {"name": target_id, "owner_user": owner, "trashed": 0, "hidden": 0, "locked": 0}
	):
		return {
			"app": "lens",
			"title": frappe.db.get_value("Lens Asset", target_id, "filename"),
			"kind": "asset",
		}
	if frappe.db.exists("Lens Album", {"name": target_id, "owner_user": owner}):
		return {
			"app": "lens",
			"title": frappe.db.get_value("Lens Album", target_id, "title"),
			"kind": "album",
		}
	raise ApiError(404, "not_found", "Not found")


def _assets_of(row) -> str:
	"""SQL condition (alias a) for the assets a link shows."""
	if row.target_type == "lens_asset":
		return "a.name = %(target)s"
	return "a.name in (select asset from `tabLens Album Item` where album = %(target)s)"


# What a public link shows (CLD-05): never trashed, hidden (Live Photo motion parts) or Locked Folder assets.
VISIBLE = "a.trashed = 0 and a.hidden = 0 and a.locked = 0"


def covers(row, ref_id: str) -> bool:
	"""The shown assets, and the motion parts of their Live Photos. Transfer re-checks every link-bound
	URL and archive entry with this, so a photo locked or trashed after sharing stops loading at once."""
	return bool(
		frappe.db.sql(
			f"""select 1 from `tabLens Asset` a where {VISIBLE} and {_assets_of(row)}
			and (a.ref = %(ref)s or a.live_video in
				(select name from `tabLens Asset` where ref = %(ref)s and trashed = 0 and locked = 0))
			limit 1""",
			{"target": row.target_id, "ref": ref_id},
		)
	)


def _shown(row) -> list:
	"""The link's visible assets (all fields), in capture order."""
	return frappe.db.sql(
		f"""select {_cols()} from `tabLens Asset` a where {VISIBLE} and {_assets_of(row)}
		order by a.taken_at, a.name""",
		{"target": row.target_id},
		as_dict=True,
	)


def _cols() -> str:
	return ", ".join(
		"a." + c.strip() if c.strip() != "`blob`" else "a.`blob`" for c in lens.ASSET_FIELDS.split(",")
	)


def _public(rows: list, owner: str) -> list[dict]:
	items = {m.name: m for m in (media.item(r.blob) for r in rows if r.blob) if m}
	out = []
	for r in rows:
		m = items.get(r.blob)
		links = media.links(owner, m, r.ref)  # bound to the share link of this request
		live = None
		if r.live_video:
			v = frappe.db.get_value("Lens Asset", r.live_video, ["ref", "blob"], as_dict=True)
			if v:
				vl = media.links(owner, media.item(v.blob), v.ref)
				live = vl.get("play") or None
		out.append(
			{
				"id": r.name,
				"kind": r.kind,
				"filename": r.filename,
				"taken_at": r.taken_at,
				"width": int(r.width or 0),
				"height": int(r.height or 0),
				"duration": float(r.duration or 0),
				"size": int(r.size or 0),
				"thumb": links.get("thumb"),
				"preview": links.get("preview"),
				"play": links.get(
					"play"
				),  # browser copy; videos that play as uploaded need the download permission
				"playback": m.get("playback") if m else None,
				"live": bool(r.live_video),
				"live_play": live,
			}
		)
	return out


def content(row, params: dict) -> dict:
	if row.target_type == "lens_asset":
		rows = _shown(row)
		if not rows:
			raise _gone()
		return {"kind": "asset", "item": _public(rows, row.owner_user)[0]}
	title = frappe.db.get_value("Lens Album", row.target_id, "title")
	if title is None:
		raise _gone()
	cond, args = "", {"target": row.target_id, "limit": PAGE + 1}
	if params.get("before"):
		taken, _, name = params["before"].partition("|")
		cond = "and (a.taken_at < %(b_taken)s or (a.taken_at = %(b_taken)s and a.name < %(b_name)s))"
		args.update(b_taken=taken, b_name=name)
	rows = frappe.db.sql(
		f"""select {_cols()} from `tabLens Asset` a where {VISIBLE} and {_assets_of(row)} {cond}
		order by a.taken_at desc, a.name desc limit %(limit)s""",
		args,
		as_dict=True,
	)
	more = len(rows) > PAGE
	rows = rows[:PAGE]
	total = frappe.db.sql(
		f"select count(*) from `tabLens Asset` a where {VISIBLE} and {_assets_of(row)}",
		{"target": row.target_id},
	)[0][0]
	return {
		"kind": "album",
		"title": title,
		"total": int(total),
		"items": _public(rows, row.owner_user),
		"next": f"{rows[-1].taken_at}|{rows[-1].name}" if more else None,
	}


def download_ref(row, item_id: str | None):
	asset_id = item_id or row.target_id
	if row.target_type == "lens_asset" and asset_id != row.target_id:
		raise ApiError(404, "not_found", "Not found")
	a = frappe.db.get_value(
		"Lens Asset", asset_id, ["name", "ref", "filename", "trashed", "hidden", "locked"], as_dict=True
	)
	# Only an asset the link shows, by its id: a hidden motion part or a locked photo is never one.
	if not a or a.trashed or a.hidden or a.locked or not covers(row, a.ref):
		raise ApiError(404, "not_found", "Not found")
	ref = frappe.db.get_value(
		"Cloudy Object Ref", a.ref, ["name", "blob", "filename", "content_type"], as_dict=True
	)
	return ref, a.filename


def archive_entries(row, params: dict) -> tuple[str, list[tuple[str, str]]]:
	if row.target_type == "lens_asset":
		rows = _shown(row)
		if not rows:
			raise _gone()
		return rows[0].filename.rsplit(".", 1)[0], lens.archive_rows(rows)
	title = frappe.db.get_value("Lens Album", row.target_id, "title")
	if title is None:
		raise _gone()
	return title, lens.archive_rows(_shown(row))


def owner_links(user: str) -> list[dict]:
	"""The owner's Lens links (design 36, "Liens partagés"), newest first, each with the thumbnail of
	its photo or of its album's cover. Revoked links are left out; expired ones stay, marked."""
	from cloudy_core import links as core_links

	rows = [
		r
		for r in core_links.list_for(user)
		if r["target_type"] in ("lens_asset", "lens_album") and r["status"] != "revoked"
	]
	albums = [r["target_id"] for r in rows if r["target_type"] == "lens_album"]
	covers = {}
	if albums:
		for album, cover in frappe.db.sql(
			"""select al.name, coalesce(al.cover_asset, (select a.name from `tabLens Album Item` i
				join `tabLens Asset` a on a.name = i.asset
				where i.album = al.name and a.trashed = 0 and a.hidden = 0 and a.locked = 0
				order by a.taken_at desc limit 1))
			from `tabLens Album` al where al.name in %s and al.owner_user = %s""",
			(tuple(albums), user),
		):
			covers[album] = cover
	wanted = {r["target_id"] for r in rows if r["target_type"] == "lens_asset"} | {
		c for c in covers.values() if c
	}
	thumbs = {}
	if wanted:
		assets = frappe.db.sql(
			f"""select {lens.ASSET_FIELDS} from `tabLens Asset`
			where name in %s and owner_user = %s and trashed = 0 and locked = 0""",
			(tuple(wanted), user),
			as_dict=True,
		)
		thumbs = {v["id"]: v["thumb"] for v in lens.views(assets, user)}
	for r in rows:
		key = r["target_id"] if r["target_type"] == "lens_asset" else covers.get(r["target_id"])
		r["thumb"] = thumbs.get(key) if key else None
	return rows
