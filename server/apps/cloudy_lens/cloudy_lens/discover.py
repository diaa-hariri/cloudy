"""Search and discovery: one filter contract for every search, the filter options, Explore, the Places
directory and Recently added (as in Immich v3.4.2's search, explore, places and recently-added pages).

The filter contract (`parse`) is the same for the search page, the global search panel, place and person
galleries and, later, the native apps. Every query is limited to the caller's own library first (owner,
not hidden, not in the trash), so results, counts, options and covers never show anything else.

Text modes say how the words are read, and are never silently swapped: `context` (what the photo shows,
SigLIP 2), `filename`, `description`, `path` (the folder the file came from, when the device said),
`ocr` (text in the picture) and `metadata` (file name, camera, place or person, the earlier search).
Places are identified by country code, region and place name together (the offline gazetteer's names),
so two places with the same name in different regions or countries stay apart.
"""

from __future__ import annotations

import datetime as dt
import re

import frappe
from cloudy_core.api.router import ApiError
from frappe.utils import cint, flt

MODES = ("context", "filename", "description", "path", "ocr", "metadata")
SORTS = ("relevance", "newest", "oldest", "added")
KINDS = ("photo", "video", "live")
ARCHIVE = ("exclude", "include", "only")
PAGE = 200
SMART_PAGE = 100
MAX_PEOPLE = 20
OPTIONS_TTL = 60
UNKNOWN = "-"  # country/region "unknown" in filters


def _invalid(field: str, message: str = "invalid") -> ApiError:
	return ApiError(400, "validation_error", "Invalid request", errors=[{"field": field, "message": message}])


def _date(value, field: str) -> str | None:
	if not value:
		return None
	try:
		return dt.date.fromisoformat(str(value)[:10]).isoformat()
	except ValueError:
		raise _invalid(field, "YYYY-MM-DD") from None


def parse(q: dict) -> dict:
	"""The validated filter set from query parameters (legacy names accepted: person, place, archived)."""
	f: dict = {}
	text = str(q.get("q") or "").strip()[:300]
	if text:
		f["q"] = text
	mode = q.get("mode") or ("context" if text else None)
	if mode and mode not in MODES:
		raise _invalid("mode")
	f["mode"] = mode
	people = [p for p in str(q.get("people") or q.get("person") or "").split(",") if p]
	if len(people) > MAX_PEOPLE or any(not re.fullmatch(r"[0-9a-f-]{36}", p) for p in people):
		raise _invalid("people")
	f["people"] = list(dict.fromkeys(people))
	f["people_match"] = "all" if q.get("people_match") == "all" else "any"
	for key in ("country", "region"):
		if q.get(key):
			f[key] = str(q[key])[:140]
	city = q.get("city") or q.get("place")
	if city:
		f["city"] = str(city)[:140]
	if q.get("location") in ("with", "without"):
		f["location"] = q["location"]
	if q.get("bbox"):
		f["bbox"] = q["bbox"]
	f["from"], f["to"] = _date(q.get("from"), "from"), _date(q.get("to"), "to")
	f["added_from"], f["added_to"] = (
		_date(q.get("added_from"), "added_from"),
		_date(q.get("added_to"), "added_to"),
	)
	if q.get("kind"):
		if q["kind"] not in KINDS:
			raise _invalid("kind")
		f["kind"] = q["kind"]
	for key in ("make", "model", "lens"):
		if q.get(key):
			f[key] = str(q[key])[:120]
	f["favorite"] = q.get("favorite") in (True, "true", "1", 1)
	archive = q.get("archive") or ("include" if q.get("archived") in (True, "true", "1", 1) else "exclude")
	if archive not in ARCHIVE:
		raise _invalid("archive")
	f["archive"] = archive
	if q.get("album"):
		if not re.fullmatch(r"[0-9a-f-]{36}", str(q["album"])):
			raise _invalid("album")
		f["album"] = q["album"]
	f["no_album"] = q.get("no_album") in (True, "true", "1", 1)
	sort = q.get("sort") or ("relevance" if f["mode"] == "context" and text else "newest")
	if sort not in SORTS:
		raise _invalid("sort")
	f["sort"] = sort
	f["offset"] = min(max(0, cint(q.get("offset"))), 100_000)
	return f


def where(user: str, f: dict) -> tuple[list[str], dict]:
	"""Conditions for everything but the text (the asset as `a`, its media item as `m`)."""
	from cloudy_lens import geo

	w = ["a.owner_user = %(user)s", "a.hidden = 0 and a.locked = 0", "a.trashed = 0"]
	p: dict = {"user": user}
	if f["archive"] == "exclude":
		w.append("a.archived = 0")
	elif f["archive"] == "only":
		w.append("a.archived = 1")
	if f["people"]:
		p["people"] = tuple(f["people"])
		if f["people_match"] == "all":
			for i, person in enumerate(f["people"]):
				p[f"person{i}"] = person
				w.append(
					f"exists (select 1 from `tabLens Face` pf{i} where pf{i}.asset = a.name"
					f" and pf{i}.person = %(person{i})s and pf{i}.owner_user = %(user)s and pf{i}.rejected = 0)"
				)
		else:
			w.append(
				"a.name in (select asset from `tabLens Face` where person in %(people)s"
				" and owner_user = %(user)s and rejected = 0)"
			)
	# Place and camera from the asset's own copy (D-098): no join, and indexed per library.
	for key, col in (("country", "a.loc_country"), ("region", "a.loc_region"), ("city", "a.loc_name")):
		if f.get(key) == UNKNOWN:
			w.append(f"a.loc_known = 1 and {col} is null")
		elif f.get(key):
			p[key] = f[key]
			w.append(f"{col} = %({key})s")
	if f.get("location") == "with":
		w.append("a.loc_known = 1")
	elif f.get("location") == "without":
		w.append("a.loc_known = 0")
	if f.get("bbox"):
		south, west, north, east = f["bbox"]
		p.update(south=south, north=north, west=west, east=east)
		w.append(f"{geo.LOCATED} = 1 and {geo.LAT} between %(south)s and %(north)s")
		w.append(
			f"{geo.LON} between %(west)s and %(east)s"
			if west <= east
			else f"({geo.LON} >= %(west)s or {geo.LON} <= %(east)s)"
		)
	if f.get("from"):
		p["from"] = f["from"]
		w.append("a.taken_at >= %(from)s")
	if f.get("to"):
		p["to"] = f["to"]
		w.append("a.taken_at < date_add(%(to)s, interval 1 day)")
	if f.get("added_from"):
		p["added_from"] = f["added_from"]
		w.append("a.creation >= %(added_from)s")
	if f.get("added_to"):
		p["added_to"] = f["added_to"]
		w.append("a.creation < date_add(%(added_to)s, interval 1 day)")
	if f.get("kind") == "live":
		w.append("a.kind = 'photo' and a.live_video is not null")
	elif f.get("kind"):
		p["kind"] = f["kind"]
		w.append("a.kind = %(kind)s")
	for key, col in (("make", "a.cam_make"), ("model", "a.cam_model"), ("lens", "a.cam_lens")):
		if f.get(key):
			p[key] = f[key]
			w.append(f"{col} = %({key})s")
	if f["favorite"]:
		w.append("a.favorite = 1")
	if f.get("album"):
		p["album"] = f["album"]
		w.append("a.name in (select asset from `tabLens Album Item` where album = %(album)s)")
	if f["no_album"]:
		w.append("not exists (select 1 from `tabLens Album Item` ai where ai.asset = a.name)")
	return w, p


def _like(text: str) -> str:
	return "%" + text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


def _text(user: str, f: dict, w: list[str], p: dict) -> str:
	"""Adds the text condition of a structured mode; returns the extra join."""
	from cloudy_lens import geo, ocr

	q, mode = f.get("q"), f["mode"]
	if not q:
		return ""
	if mode == "filename":
		p["q"] = _like(q)
		w.append("a.filename like %(q)s")
	elif mode in ("description", "path"):
		# Every word, in any order (descriptions and folder names are short texts of the owner's own).
		col = "a.description" if mode == "description" else "a.folder"
		words = [x for x in re.split(r"\s+", q) if x][:12]
		for i, word in enumerate(words):
			p[f"q{i}"] = _like(word)
			w.append(f"{col} like %(q{i})s")
	elif mode == "ocr":
		cond, extra = ocr.match_clause(q)
		p.update(extra)
		w.append(cond)
		return f" join `{ocr.TABLE}` o on o.asset = a.name and o.owner_user = %(user)s"
	else:  # metadata: file name, camera, place or a person's name
		from cloudy_core.storage import places

		p["q"] = _like(q)
		# Places also by their name in the reader's language ("Genève" finds what is stored as "Geneva").
		names, regions = places.stored_names(p["q"])
		p.update(q_names=tuple(names) or ("",), q_regions=tuple(regions) or ("",))
		w.append(
			"(a.filename like %(q)s or m.camera_make like %(q)s or m.camera_model like %(q)s or m.lens_model like %(q)s"
			f" or {geo.NAME} like %(q)s or {geo.REGION} like %(q)s or a.description like %(q)s"
			f" or {geo.NAME} in %(q_names)s or {geo.REGION} in %(q_regions)s"
			" or a.name in (select fa.asset from `tabLens Face` fa join `tabLens Person` pe on pe.name = fa.person"
			" where pe.owner_user = %(user)s and pe.label like %(q)s))"
		)
	return ""


ORDER = {
	"newest": "a.taken_at desc, a.name desc",
	"oldest": "a.taken_at asc, a.name asc",
	"added": "a.creation desc, a.name desc",
	"relevance": "a.taken_at desc, a.name desc",
}


def search(user: str, q: dict) -> dict:
	"""One page of results for a validated filter set."""
	from cloudy_lens import clip, lens

	f = parse(q)
	fallback = None
	if f.get("q") and f["mode"] == "context":
		if not clip.indexed(user):
			fallback = "not_indexed"
		elif not clip.settings()["enabled"]:
			fallback = "disabled"
		else:
			try:
				vector = clip.text_embedding(f["q"])
			except clip.Unavailable:
				fallback = "unavailable"
			else:
				return _smart(user, f, vector)
		# Context search cannot run: the client says why and offers the file-name search instead of
		# answering with something else.
		return {"items": [], "next": None, "mode": "context", "smart": fallback, "total": 0}
	w, p = where(user, f)
	join = _text(user, f, w, p)
	p.update(limit=PAGE + 1, offset=f["offset"])
	cond = " and ".join(w)
	rows = frappe.db.sql(
		f"""select {lens._columns()} from `tabLens Asset` a left join `tabCloudy Media Item` m on m.name = a.`blob`{join}
		where {cond} order by {ORDER[f["sort"]]} limit %(limit)s offset %(offset)s""",
		p,
		as_dict=True,
	)
	more = len(rows) > PAGE
	rows = rows[:PAGE]
	out = {
		"items": lens.views(rows, user),
		"next": str(f["offset"] + PAGE) if more else None,
		"mode": f["mode"] or "filters",
	}
	if f["offset"] == 0:
		out["total"] = (
			len(rows)
			if not more
			else cint(
				frappe.db.sql(
					f"""select count(*) from `tabLens Asset` a left join `tabCloudy Media Item` m on m.name = a.`blob`{join}
					where {cond}""",
					p,
				)[0][0]
			)
		)
	if f["mode"] == "ocr":
		out["pending"] = cint(
			frappe.db.sql(
				"""select count(*) from `tabLens Asset` where owner_user = %s and kind = 'photo' and hidden = 0 and locked = 0
				and trashed = 0 and coalesce(ocr_state, '') in ('', 'pending', 'processing')""",
				user,
			)[0][0]
		)
	return out


def _smart(user: str, f: dict, vector: bytes) -> dict:
	"""Best matches first (cosine distance within the relevance threshold), every filter in the same query."""
	from cloudy_lens import clip, lens

	w, p = where(user, f)
	p.update(
		vec=vector.hex(),
		model=clip.MODEL,
		limit=SMART_PAGE + 1,
		offset=f["offset"],
		max_distance=flt(clip.settings()["max_distance"]),
	)
	rows = frappe.db.sql(
		f"""select {lens._columns()}, vec_distance_cosine(c.embedding, unhex(%(vec)s)) as distance
		from `tabLens Asset` a join `{clip.TABLE}` c on c.asset = a.name
		left join `tabCloudy Media Item` m on m.name = a.`blob`
		where c.owner_user = %(user)s and c.model = %(model)s and {" and ".join(w)}
		having distance <= %(max_distance)s
		order by distance, a.name limit %(limit)s offset %(offset)s""",
		p,
		as_dict=True,
	)
	more = len(rows) > SMART_PAGE
	rows = rows[:SMART_PAGE]
	pending = cint(
		frappe.db.sql(
			"""select count(*) from `tabLens Asset` where owner_user = %s and hidden = 0 and locked = 0 and trashed = 0
			and clip_state in ('pending', 'processing')""",
			user,
		)[0][0]
	)
	return {
		"items": lens.views(rows, user),
		"next": str(f["offset"] + SMART_PAGE) if more else None,
		"mode": "smart",
		"pending": pending,
		"suggestions": lens._suggestions(user, f["q"]),
	}


# --- options ---------------------------------------------------------------------------------------------


SUMMARY_TTL = 600


def changed(user: str) -> None:
	"""Something Explore or the filters show changed in this library: recompute on the next visit."""
	for part in ("places", "facts"):
		frappe.cache.delete_value(f"cloudy:lens:summary:{user}:{part}")
	from cloudy_core.storage.places import LANGS

	frappe.cache.delete_value([f"cloudy:lens:search-options:{user}:{lang}" for lang in LANGS])


def _cached(user: str, part: str, compute) -> dict | list:
	key = f"cloudy:lens:summary:{user}:{part}"
	hit = frappe.cache.get_value(key)
	if hit is None:
		hit = compute()
		frappe.cache.set_value(key, hit, expires_in_sec=SUMMARY_TTL)
	return hit


def place_counts(user: str) -> list[dict]:
	"""Every located place of the library with its number of items (outside the archive: `visible`), read
	from the index `lens_asset_facts` alone (D-098); cached until the library changes."""

	def compute():
		rows = frappe.db.sql(
			"""select a.loc_country, a.loc_region, a.loc_name, sum(a.archived = 0), count(*)
			from `tabLens Asset` a force index (lens_asset_facts)
			where a.owner_user = %s and a.hidden = 0 and a.locked = 0 and a.trashed = 0 and a.loc_known = 1
			group by a.loc_country, a.loc_region, a.loc_name""",
			user,
		)
		out = [
			{"country": c or "", "region": r or "", "name": n or "", "visible": cint(v), "count": cint(t)}
			for c, r, n, v, t in rows
		]
		out.sort(key=lambda p: (-p["count"], p["name"]))
		return out

	return _cached(user, "places", compute)


def _covers(user: str, places: list[dict]) -> dict[str, str]:
	"""The newest item taken at each place (as Immich, any photo or video of the place), one index
	lookup per place in a single statement: the index is read backwards from the newest capture date
	until the first visible item."""
	if not places:
		return {}
	parts, params = [], {"user": user}
	for i, p in enumerate(places):
		params.update({f"c{i}": p["country"] or None, f"r{i}": p["region"] or None, f"n{i}": p["name"]})
		cond = (
			f"a.owner_user = %(user)s and a.loc_name = %(n{i})s and a.loc_country <=> %(c{i})s"
			f" and a.loc_region <=> %(r{i})s and a.hidden = 0 and a.locked = 0 and a.trashed = 0 and a.archived = 0"
		)
		parts.append(
			f"(select {i} as i, a.name from `tabLens Asset` a force index (lens_asset_place)"
			f" where {cond} order by a.taken_at desc limit 1)"
		)
	rows = frappe.db.sql(" union all ".join(parts), params)
	return {f"{places[i]['country']}|{places[i]['region']}|{places[i]['name']}": name for i, name in rows}


def _library_facts(user: str) -> dict:
	"""Cameras, lenses and what the search modes need (for the filter panel)."""

	def compute():
		gear = frappe.db.sql(
			"""select a.cam_make, a.cam_model, a.cam_lens, count(*) from `tabLens Asset` a force index (lens_asset_gear)
			where a.owner_user = %s and a.hidden = 0 and a.locked = 0 and a.trashed = 0
				and (a.cam_make is not null or a.cam_lens is not null)
			group by a.cam_make, a.cam_model, a.cam_lens""",
			user,
		)
		cameras: dict[tuple, int] = {}
		lenses: dict[str, int] = {}
		for make, model, lens_name, n in gear:
			if make:
				cameras[(make, model or "")] = cameras.get((make, model or ""), 0) + cint(n)
			if lens_name:
				lenses[lens_name] = lenses.get(lens_name, 0) + cint(n)
		flags = frappe.db.sql(
			"""select max(coalesce(a.description, '') <> ''), max(coalesce(a.folder, '') <> ''),
				max(a.kind = 'video'), max(a.live_video is not null), min(a.taken_at), max(a.taken_at)
			from `tabLens Asset` a where a.owner_user = %s and a.hidden = 0 and a.locked = 0 and a.trashed = 0""",
			user,
		)[0]
		return {
			"cameras": [
				{"make": mk, "model": md, "count": n}
				for (mk, md), n in sorted(cameras.items(), key=lambda x: (x[0][0].lower(), -x[1]))
			][:500],
			"lenses": [{"lens": ln, "count": n} for ln, n in sorted(lenses.items(), key=lambda x: -x[1])][
				:300
			],
			"described": bool(cint(flags[0])),
			"foldered": bool(cint(flags[1])),
			"videos": bool(cint(flags[2])),
			"live": bool(cint(flags[3])),
			"dates": {"first": flags[4], "last": flags[5]},
		}

	return _cached(user, "facts", compute)


def _option_places(rows: list[dict], lang: str) -> list[dict]:
	"""Filter places: stored names as values, names in the reader's language as labels."""
	from cloudy_core.storage import places as gazetteer

	shown = [{"name": p["name"], "region": p["region"], "country": p["country"]} for p in rows]
	gazetteer.localize(shown, lang)
	return [
		{
			"country": p["country"],
			"region": p["region"],
			"name": p["name"],
			"count": p["count"],
			"label": s["name"],
			"region_label": s["region"],
		}
		for p, s in zip(rows, shown, strict=True)
	]


def options(user: str) -> dict:
	"""What the filters can offer, from the caller's own library (cached a minute per account and language).
	Places keep their stored names as filter values, with `label` and `region_label` to show."""
	from cloudy_core.storage import places as gazetteer

	lang = gazetteer.request_lang()
	key = f"cloudy:lens:search-options:{user}:{lang}"
	hit = frappe.cache.get_value(key)
	if hit:
		return hit
	from cloudy_lens import clip, faces, ocr

	facts = _library_facts(user)
	albums = frappe.db.sql(
		"""select al.name as id, al.title from `tabLens Album` al where al.owner_user = %(user)s
		or exists (select 1 from `tabLens Album Share` sh where sh.album = al.name and sh.user = %(user)s)
		order by al.title limit 1000""",
		{"user": user},
		as_dict=True,
	)
	people = [
		{"id": p["id"], "name": p["name"], "thumb": p["thumb"], "assets": p["assets"]}
		for p in faces.people(user, include_hidden=False, brief=True)["people"]
	]
	out = {
		"people": people,
		"places": _option_places(place_counts(user)[:5000], lang),
		"cameras": facts["cameras"],
		"lenses": facts["lenses"],
		"albums": albums,
		"modes": {
			"context": clip.indexed(user) > 0,
			"filename": True,
			"description": facts["described"],
			"path": facts["foldered"],
			"ocr": ocr.indexed(user) > 0,
		},
		"media": {"videos": facts["videos"], "live": facts["live"]},
		"dates": facts["dates"],
	}
	frappe.cache.set_value(key, out, expires_in_sec=OPTIONS_TTL)
	return out


# --- explore ---------------------------------------------------------------------------------------------


def _places(user: str, limit: int | None = None, min_count: int = 1) -> list[dict]:
	"""Places of the library (named, outside the archive) with their number of items and a cover: the
	newest item taken there (a stable choice that needs no processing; Immich takes any item of the city)."""
	from cloudy_lens import geo

	rows = [p for p in place_counts(user) if p["name"] and p["visible"] >= min_count]
	rows.sort(key=lambda p: (-p["visible"], p["name"]))
	rows = rows[: limit or None]
	covers = _covers(user, rows)
	views = {v["id"]: v for v in geo.views_for(user, list(covers.values()))} if covers else {}
	from cloudy_core.storage import places

	out = []
	for r in rows:
		key = places.place_key(r["country"], r["region"], r["name"])
		view = views.get(covers.get(key, "")) or {}
		out.append(
			{
				"key": key,
				"name": r["name"],
				"region": r["region"],
				"country": r["country"],
				"count": r["visible"],
				"thumb": view.get("thumb"),
				"tile": view.get("tile"),
			}
		)
	places.localize(out)  # shown names only: keys stay those of the stored names
	return out


def explore(user: str) -> dict:
	"""Explore (as in Immich): named people, places and the most recently added items, one row each."""
	from cloudy_lens import faces, lens

	people = [
		{
			"id": p["id"],
			"name": p["name"],
			"thumb": p["thumb"],
			"assets": p["assets"],
			"favorite": p["favorite"],
		}
		for p in faces.people(user, include_hidden=False, brief=True)["people"]
		if p["name"]
	][:40]
	places = _places(user, limit=40, min_count=5)
	if len(places) < 6:  # a small library: every place counts
		places = _places(user, limit=40)
	rows = frappe.db.sql(
		f"""select {lens.ASSET_FIELDS} from `tabLens Asset` force index (lens_asset_added)
		where owner_user = %s and hidden = 0 and locked = 0 and trashed = 0 and archived = 0
		order by creation desc, name desc limit 30""",
		user,
		as_dict=True,
	)
	return {"people": people, "places": places, "recent": lens.views(rows, user)}


def places_directory(user: str) -> dict:
	"""Every place of the library with its cover; the client groups, filters and searches them."""
	places = _places(user)
	return {"places": places, "total": len(places)}


def recent(user: str, before: str | None = None) -> dict:
	"""Recently added: by the date items came into Cloudy (upload or import), newest first; the
	capture date does not matter here. Pages follow a cursor so new uploads do not shift them."""
	from cloudy_lens import lens

	params: dict = {"user": user, "limit": PAGE + 1}
	cond = ""
	if before:
		created, _, name = before.partition("|")
		params.update(b_created=created, b_name=name)
		cond = "and (creation < %(b_created)s or (creation = %(b_created)s and name < %(b_name)s))"
	rows = frappe.db.sql(
		f"""select {lens.ASSET_FIELDS} from `tabLens Asset` force index (lens_asset_added)
		where owner_user = %(user)s and hidden = 0 and locked = 0 and trashed = 0 and archived = 0 {cond}
		order by creation desc, name desc limit %(limit)s""",
		params,
		as_dict=True,
	)
	more = len(rows) > PAGE
	rows = rows[:PAGE]
	items = lens.views(rows, user)
	for v, r in zip(items, rows, strict=True):
		v["added_at"] = r.creation
	return {"items": items, "next": f"{rows[-1].creation}|{rows[-1].name}" if more else None}
