"""Places: where photos were taken, as the application shows it.

A photo's location comes from its file (Cloudy Media Item, read by cloudy-media) unless its owner changed
it: `geo_mode` 'set' (a corrected location, with its place name) or 'removed' (hidden in Cloudy). The
original file is never modified, and 'reset' returns to the file's location. Place names come from the
offline GeoNames gazetteer; no coordinates leave the server.

The SQL expressions below need the asset as `a` and its media item as `m` (left join).
"""

from __future__ import annotations

import frappe
from cloudy_core.api.router import ApiError
from cloudy_core.storage import media
from frappe.utils import cint, flt

MODE = "coalesce(a.geo_mode, '')"
LOCATED = f"(case {MODE} when 'set' then 1 when 'removed' then 0 else coalesce(m.latitude <> 0 or m.longitude <> 0, 0) end)"
LAT = f"(case {MODE} when 'set' then a.geo_latitude else m.latitude end)"
LON = f"(case {MODE} when 'set' then a.geo_longitude else m.longitude end)"
NAME = f"(case {MODE} when 'set' then a.geo_place_name when 'removed' then null else m.place_name end)"
REGION = f"(case {MODE} when 'set' then a.geo_place_region when 'removed' then null else m.place_region end)"
COUNTRY = (
	f"(case {MODE} when 'set' then a.geo_place_country when 'removed' then null else m.place_country end)"
)
VISIBLE = "a.owner_user = %(user)s and a.hidden = 0 and a.locked = 0 and a.trashed = 0 and a.archived = 0"
FROM = "`tabLens Asset` a left join `tabCloudy Media Item` m on m.name = a.`blob`"


def points(user: str) -> dict:
	"""Every located, visible photo and video in compact rows for the map, with the counts that explain
	what is not on it: [id, latitude, longitude, taken (epoch seconds), place index, video]. Places are
	[name, region, country, key]: names in the reader's language, the key stable (places.place_key)."""
	from cloudy_core.storage import places as gazetteer

	rows = frappe.db.sql(
		f"""select a.name, {LAT} as lat, {LON} as lon, unix_timestamp(a.taken_at) as t,
			{NAME} as name, {REGION} as region, {COUNTRY} as country, a.kind
		from {FROM} where {VISIBLE} and {LOCATED} = 1
		order by a.taken_at desc limit 200000""",
		{"user": user},
	)
	index: dict[tuple, int] = {}
	places, out = [], []
	for asset, lat, lon, t, name, region, country, kind in rows:
		key = (name or "", region or "", country or "")
		if key not in index:
			index[key] = len(places)
			places.append({"name": key[0], "region": key[1], "country": key[2]})
		out.append([asset, round(flt(lat), 5), round(flt(lon), 5), cint(t), index[key], int(kind == "video")])
	keys = [gazetteer.place_key(p["country"], p["region"], p["name"]) for p in places]
	gazetteer.localize(places)
	counts = frappe.db.sql(
		f"""select count(*), coalesce(sum({MODE} = 'removed'), 0), coalesce(sum({MODE} = 'set'), 0)
		from {FROM} where {VISIBLE}""",
		{"user": user},
	)[0]
	return {
		"points": out,
		"places": [[p["name"], p["region"], p["country"], k] for p, k in zip(places, keys, strict=True)],
		"counts": {
			"total": cint(counts[0]),
			"located": len(out),
			"unlocated": cint(counts[0]) - len(out),
			"removed": cint(counts[1]),
			"corrected": cint(counts[2]),
		},
	}


def unlocated_count(user: str) -> int:
	"""Visible photos and videos without an effective location (none in the file, or hidden)."""
	return cint(
		frappe.db.sql(f"select count(*) from {FROM} where {VISIBLE} and {LOCATED} = 0", {"user": user})[0][0]
	)


def views_for(user: str, ids: list[str]) -> list[dict]:
	"""Listing views of some of the caller's own assets, in the order asked (map pins and galleries)."""
	from cloudy_lens import lens

	rows = frappe.db.sql(
		f"select {lens.ASSET_FIELDS} from `tabLens Asset` where name in %(ids)s and owner_user = %(user)s and trashed = 0",
		{"ids": tuple(ids), "user": user},
		as_dict=True,
	)
	order = {i: n for n, i in enumerate(ids)}
	return sorted(lens.views(rows, user), key=lambda v: order.get(v["id"], 0))


def thumbs(user: str, ids: list[str]) -> dict[str, str]:
	return {v["id"]: v["thumb"] for v in views_for(user, ids) if v.get("thumb")}


def _cover_links(user: str, ids: list[str]) -> dict[str, str]:
	return thumbs(user, [i for i in ids if i]) if ids else {}


def collections(user: str) -> dict:
	"""Countries and places with their number of items and the newest item as cover; places named in the
	reader's language, with their stable key."""
	from cloudy_core.storage import places as gazetteer

	params = {"user": user}
	countries = frappe.db.sql(
		f"""select {COUNTRY} as country, count(*) as count,
			substring_index(group_concat(a.name order by a.taken_at desc), ',', 1) as cover
		from {FROM} where {VISIBLE} and {LOCATED} = 1 and {COUNTRY} is not null
		group by country order by count desc""",
		params,
		as_dict=True,
	)
	cities = frappe.db.sql(
		f"""select {NAME} as name, {REGION} as region, {COUNTRY} as country, count(*) as count,
			avg({LAT}) as latitude, avg({LON}) as longitude, max(a.taken_at) as latest,
			substring_index(group_concat(a.name order by a.taken_at desc), ',', 1) as cover
		from {FROM} where {VISIBLE} and {LOCATED} = 1 and {NAME} is not null
		group by name, region, country order by count desc limit 500""",
		params,
		as_dict=True,
	)
	links = _cover_links(user, [r.cover for r in countries] + [r.cover for r in cities])
	out = {
		"countries": [
			{"country": r.country, "count": cint(r.count), "thumb": links.get(r.cover)} for r in countries
		],
		"cities": [
			{
				"key": gazetteer.place_key(r.country, r.region, r.name),
				"name": r.name,
				"region": r.region or None,
				"country": r.country,
				"count": cint(r.count),
				"latitude": round(flt(r.latitude), 4),
				"longitude": round(flt(r.longitude), 4),
				"latest": r.latest,
				"thumb": links.get(r.cover),
			}
			for r in cities
		],
	}
	gazetteer.localize(out["cities"])
	return out


def location(a, m) -> dict:
	"""An asset's effective location for its details: coordinates, place, and where it comes from."""
	mode = a.get("geo_mode") or ""
	file_located = bool(m and (m.latitude or m.longitude))
	if mode == "set":
		lat, lon = flt(a.geo_latitude), flt(a.geo_longitude)
		place = {
			"name": a.geo_place_name,
			"region": a.geo_place_region or None,
			"country": a.geo_place_country,
		}
		has_place = bool(a.geo_place_name)
	elif mode == "removed" or not file_located:
		lat = lon = None
		place, has_place = None, False
	else:
		lat, lon = flt(m.latitude), flt(m.longitude)
		place = {"name": m.place_name, "region": m.place_region or None, "country": m.place_country}
		has_place = bool(m.get("place_name"))
	return {
		"latitude": lat,
		"longitude": lon,
		"place": place if has_place else None,
		"location_source": "manual"
		if mode == "set"
		else "removed"
		if mode == "removed"
		else "file"
		if file_located
		else None,
		"file_location": bool(file_located),
	}


def set_location(user: str, ids: list[str], b: dict) -> int:
	"""Correct (set), hide (remove) or restore (reset) the location of the caller's assets in Cloudy.
	Live Photo motion parts follow their photo. Files are never changed."""
	from cloudy_core.storage import places

	mode = b["mode"]
	values: dict
	if mode == "set":
		place = places.by_id(b["place"]) if b.get("place") else None
		if b.get("place") and not place:
			raise ApiError(404, "not_found", "Not found")
		lat = flt(place.latitude if place and b.get("latitude") is None else b.get("latitude"))
		lon = flt(place.longitude if place and b.get("longitude") is None else b.get("longitude"))
		if not (-90 <= lat <= 90 and -180 <= lon <= 180) or (lat == 0 and lon == 0):
			raise ApiError(
				400,
				"validation_error",
				"Invalid request",
				errors=[{"field": "latitude", "message": "out of range"}],
			)
		named = (place.name, place.region, place.country) if place else places.nearest_place(lat, lon)
		name, region, cc = named or (None, None, None)
		values = {
			"geo_mode": "set",
			"geo_latitude": lat,
			"geo_longitude": lon,
			"geo_place_name": name,
			"geo_place_region": region or None,
			"geo_place_country": cc,
		}
	else:
		values = {
			"geo_mode": "removed" if mode == "remove" else None,
			"geo_latitude": 0,
			"geo_longitude": 0,
			"geo_place_name": None,
			"geo_place_region": None,
			"geo_place_country": None,
		}
	rows = frappe.db.sql(
		"select name, live_video from `tabLens Asset` where name in %s and owner_user = %s for update",
		(tuple(ids), user),
		as_dict=True,
	)
	targets = [r.name for r in rows] + [r.live_video for r in rows if r.live_video]
	for name in targets:
		frappe.db.set_value("Lens Asset", name, values)
	from cloudy_lens import lens

	lens.sync_facts(names=targets)
	return len(rows)


def motion_links(user: str, rows: list) -> dict[str, str]:
	"""Hover previews of Live Photos: the motion part's motion.mp4, keyed by the photo's id."""
	live = {r.live_video: r.name for r in rows if r.get("live_video")}
	if not live:
		return {}
	parts = frappe.db.sql(
		"""select a.name, a.ref, m.object_key from `tabLens Asset` a join `tabCloudy Media Item` m on m.name = a.`blob`
		where a.name in %s and m.state = 'ready' and find_in_set('motion', m.variants)""",
		(tuple(live),),
		as_dict=True,
	)
	scope = media.link_scope() if parts else None
	return {live[p.name]: media.derived_link(user, p.ref, p.object_key, "motion", scope) for p in parts}
