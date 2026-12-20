"""Offline place names for located photos and videos (GeoNames cities1000, CC BY 4.0, prepared by
`cloudy.sh geo-data` into data/geonames/places.tsv). Coordinates never leave the server.

The table (about 170,000 places, ~25 MB in memory) is loaded only inside the background job that names
items, never in web requests."""

from __future__ import annotations

import math
import os

import frappe
from frappe.utils import cint

from cloudy_core import jobs

PLACES_FILE = os.environ.get("CLOUDY_PLACES_FILE", "/workspace/cloudy/data/geonames/places.tsv")
MAX_KM = 50  # beyond this the nearest town is not a fair description (sea, wilderness)
BATCH = 500


def available() -> bool:
	return os.path.exists(PLACES_FILE)


def _load() -> dict[tuple[int, int], list[tuple[float, float, str, str, str]]]:
	grid: dict[tuple[int, int], list] = {}
	with open(PLACES_FILE, encoding="utf-8") as f:
		for line in f:
			lat, lon, name, region, cc = line.rstrip("\n").split("\t")
			la, lo = float(lat), float(lon)
			grid.setdefault((math.floor(la), math.floor(lo)), []).append((la, lo, name, region, cc))
	return grid


def _km(a_lat, a_lon, b_lat, b_lon) -> float:
	p = math.pi / 180
	h = (
		math.sin((b_lat - a_lat) * p / 2) ** 2
		+ math.cos(a_lat * p) * math.cos(b_lat * p) * math.sin((b_lon - a_lon) * p / 2) ** 2
	)
	return 12742 * math.asin(math.sqrt(h))


def nearest(grid, lat: float, lon: float) -> tuple[str, str, str] | None:
	best, best_km = None, MAX_KM
	cy, cx = math.floor(lat), math.floor(lon)
	for dy in (-1, 0, 1):
		for dx in (-1, 0, 1):
			x = (cx + dx + 180) % 360 - 180  # wraps across the antimeridian
			for la, lo, name, region, cc in grid.get((cy + dy, x), ()):
				km = _km(lat, lon, la, lo)
				if km < best_km:
					best, best_km = (name, region, cc), km
	return best


def assign_pending(limit: int = 100_000) -> int:
	"""Names every processed, located item not checked yet (background job)."""
	if not available():
		return 0
	rows = frappe.db.sql(
		"""select name, latitude, longitude from `tabCloudy Media Item`
		where state = 'ready' and place_checked = 0 and (latitude <> 0 or longitude <> 0) limit %s""",
		cint(limit),
		as_dict=True,
	)
	if not rows:
		return 0
	grid = _load()
	named: list[str] = []
	for i, r in enumerate(rows, 1):
		found = nearest(grid, float(r.latitude), float(r.longitude))
		name, region, cc = found or (None, None, None)
		frappe.db.set_value(
			"Cloudy Media Item",
			r.name,
			{"place_name": name, "place_region": region, "place_country": cc, "place_checked": 1},
			update_modified=False,
		)
		named.append(r.name)
		if i % BATCH == 0:
			_named(named)
			frappe.db.commit()
	_named(named)
	frappe.db.commit()
	return len(rows)


def _named(blobs: list[str]) -> None:
	"""Apps keep their own copy of place names (`cloudy_media_places` hook); no reprocessing."""
	if blobs:
		for handler in frappe.get_hooks("cloudy_media_places"):
			frappe.get_attr(handler)(blobs=list(blobs))
		blobs.clear()


def schedule() -> None:
	"""Queue naming after new located items (one job at a time; it picks up everything pending)."""
	jobs.enqueue_once(
		"cloudy_core.storage.places.assign_pending",
		"cloudy-places",
		queue="long",
		enqueue_after_commit=True,
	)


# --- location search table (Cloudy Place) ------------------------------------------------------------------

CITIES_ZIP = os.path.join(os.path.dirname(PLACES_FILE), "cities1000.zip")
ADMIN1_FILE = os.path.join(os.path.dirname(PLACES_FILE), "admin1CodesASCII.txt")


def load_table() -> int:
	"""Fill Cloudy Place from GeoNames cities1000 (offline location search and manual locations).
	Replaces the table's content; about 170,000 rows."""
	import csv
	import io
	import zipfile

	if not os.path.exists(CITIES_ZIP):
		return 0
	admin1 = {}
	if os.path.exists(ADMIN1_FILE):
		with open(ADMIN1_FILE, encoding="utf-8") as f:
			for line in f:
				parts = line.rstrip("\n").split("\t")
				if len(parts) >= 2:
					admin1[parts[0]] = parts[1]
	frappe.db.sql("delete from `tabCloudy Place`")
	cols = (
		"name, geonameid, place_name, ascii_name, alt_names, latitude, longitude, country, region, population"
	)
	batch, total = [], 0
	with zipfile.ZipFile(CITIES_ZIP) as z, z.open("cities1000.txt") as raw:
		for row in csv.reader(
			io.TextIOWrapper(raw, encoding="utf-8"), delimiter="\t", quoting=csv.QUOTE_NONE
		):
			if len(row) < 15:
				continue
			alt = ",".join(n for n in row[3].split(",") if n and not n.startswith("http"))[:1000]
			batch.append(
				(row[0], cint(row[0]), row[1][:140], row[2][:140], alt, float(row[4]), float(row[5]),
				 row[8], admin1.get(f"{row[8]}.{row[10]}", "")[:140], cint(row[14]))
			)  # fmt: skip
			if len(batch) == 2000:
				total += _insert(cols, batch)
				batch = []
	total += _insert(cols, batch)
	frappe.db.commit()
	return total


def _insert(cols: str, rows: list) -> int:
	if rows:
		marks = ", ".join(["(%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"] * len(rows))
		frappe.db.sql(
			f"insert into `tabCloudy Place` ({cols}) values {marks}", tuple(v for r in rows for v in r)
		)
	return len(rows)


def search(q: str, limit: int = 10) -> list[dict]:
	"""Places whose name starts with the text, then places known by another name starting with it
	(GeoNames alternate names, through a full-text index); largest first."""
	import re

	q = (q or "").strip()
	if len(q) < 2:
		return []
	esc = q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
	cols = "geonameid as id, place_name as name, region, country, latitude, longitude, population"
	rows = frappe.db.sql(
		f"""select {cols} from `tabCloudy Place` where place_name like %(prefix)s
		union select {cols} from `tabCloudy Place` where ascii_name like %(prefix)s
		order by population desc limit %(limit)s""",
		{"prefix": esc + "%", "limit": cint(limit)},
		as_dict=True,
	)
	words = [w for w in re.split(r"[^\w]+", q) if len(w) >= 3]
	if len(rows) < limit and words:
		seen = {r.id for r in rows}
		more = frappe.db.sql(
			f"""select {cols} from `tabCloudy Place`
			where match(alt_names) against (%(terms)s in boolean mode)
			order by population desc limit %(limit)s""",
			{"terms": " ".join(f"+{w}*" for w in words), "limit": cint(limit)},
			as_dict=True,
		)
		rows += [r for r in more if r.id not in seen][: limit - len(rows)]
	out = [{**r, "id": cint(r.id), "population": cint(r.population)} for r in rows]
	localize(out)  # found by any of its names (alternate names), shown in the reader's language
	return out


def by_id(geonameid: int) -> dict | None:
	return frappe.db.get_value(
		"Cloudy Place",
		{"geonameid": cint(geonameid)},
		["geonameid as id", "place_name as name", "region", "country", "latitude", "longitude"],
		as_dict=True,
	)


def nearest_place(lat: float, lon: float) -> tuple[str, str, str] | None:
	"""Like `nearest`, through the indexed table (for one location in a web request)."""
	rows = frappe.db.sql(
		"""select latitude, longitude, place_name, region, country from `tabCloudy Place`
		where latitude between %(s)s and %(n)s and longitude between %(w)s and %(e)s""",
		{"s": lat - 0.5, "n": lat + 0.5, "w": lon - 0.7, "e": lon + 0.7},
	)
	best, best_km = None, MAX_KM
	for la, lo, name, region, cc in rows:
		km = _km(lat, lon, float(la), float(lo))
		if km < best_km:
			best, best_km = (name, region, cc), km
	return best


def major(min_population: int = 100_000) -> list[list]:
	"""Large cities [name, country, latitude, longitude, population] for map labels without map tiles, named
	in the reader's language (cached for a day per language; public GeoNames data)."""
	lang = request_lang()
	key = f"cloudy:places:major:{cint(min_population)}:{lang}"
	cached = frappe.cache.get_value(key)
	if cached is not None:
		return cached
	rows = frappe.db.sql(
		"""select place_name as name, region, country, latitude, longitude, population from `tabCloudy Place`
		where population >= %s order by population desc limit 8000""",
		cint(min_population),
		as_dict=True,
	)
	localize(rows, lang)
	out = [
		[r.name, r.country, round(float(r.latitude), 4), round(float(r.longitude), 4), cint(r.population)]
		for r in rows
	]
	frappe.cache.set_value(key, out, expires_in_sec=86400)
	return out


# --- names in the reader's language (Cloudy Place Name) ----------------------------------------------------

NAMES_FILE = os.path.join(os.path.dirname(PLACES_FILE), "names.tsv")
LANGS = ("en", "fr", "ar")  # Cloudy's languages; names.tsv holds fr and ar


def load_names() -> int:
	"""Fill Cloudy Place Name from names.tsv (`cloudy.sh geo-data`); replaces the table's content."""
	import hashlib

	if not os.path.exists(NAMES_FILE):
		return 0
	frappe.db.sql("delete from `tabCloudy Place Name`")
	batch, total = [], 0

	def flush():
		if batch:
			marks = ", ".join(["(%s, %s, %s, %s)"] * len(batch))
			frappe.db.sql(
				f"insert into `tabCloudy Place Name` (name, place_key, lang, label) values {marks}",
				tuple(v for r in batch for v in r),
			)
		return len(batch)

	with open(NAMES_FILE, encoding="utf-8") as f:
		for line in f:
			parts = line.rstrip("\n").split("\t")
			if len(parts) != 3 or parts[1] not in LANGS or len(parts[0]) > 300:
				continue
			key, lang, label = parts
			batch.append((hashlib.sha1(f"{lang}\n{key}".encode()).hexdigest(), key, lang, label[:140]))
			if len(batch) == 2000:
				total += flush()
				batch = []
	total += flush()
	frappe.db.commit()
	return total


def request_lang() -> str:
	"""The first of Cloudy's languages in the request's Accept-Language ("fr-CH" gives "fr"); English otherwise."""
	header = (
		(frappe.get_request_header("Accept-Language", "") or "") if getattr(frappe, "request", None) else ""
	)
	for part in header.split(",")[:8]:
		tag = part.split(";")[0].strip().lower()[:2]
		if tag in LANGS:
			return tag
	return "en"


def place_key(country: str | None, region: str | None, name: str | None) -> str:
	"""A place's stable identifier, "CC|region|name" from the stored (English) names, the same in every
	language: links and filters use it, never the shown name."""
	return f"{country or ''}|{region or ''}|{name or ''}"


def stored_names(pattern: str, lang: str | None = None, limit: int = 200) -> tuple[list[str], list[str]]:
	"""Stored place and region names whose name in the reader's language matches a LIKE pattern, so that
	searching "Genève" or "جنيف" finds what is stored as "Geneva". Empty for English (names are stored so)."""
	lang = lang or request_lang()
	if lang == "en":
		return [], []
	keys = frappe.db.sql_list(
		"select place_key from `tabCloudy Place Name` where lang = %s and label like %s limit %s",
		(lang, pattern, cint(limit)),
	)
	names, regions = set(), set()
	for key in keys:
		parts = key.split("|")
		if len(parts) == 3:
			names.add(parts[2])
		elif len(parts) == 2 and parts[1]:
			regions.add(parts[1])
	return sorted(names), sorted(regions)


def localize(found: list[dict | None], lang: str | None = None) -> None:
	"""Shows place and region names in the reader's language where GeoNames has one; the stored names stay
	otherwise, and under `original_name` and `original_region`. Changes the dicts in place; their keys keep
	the stored names."""
	lang = lang or request_lang()
	found = [p for p in found if p and p.get("name")]
	if not found or lang == "en":  # the stored names are English
		return
	keys = set()
	for p in found:
		cc, region = p.get("country") or "", p.get("region") or ""
		keys.add(f"{cc}|{region}|{p['name']}")
		if region:
			keys.add(f"{cc}|{region}")
	labels = dict(
		frappe.db.sql(
			"select place_key, label from `tabCloudy Place Name` where lang = %s and place_key in %s",
			(lang, tuple(keys)),
		)
	)
	if not labels:
		return
	for p in found:
		cc, region = p.get("country") or "", p.get("region") or ""
		name = labels.get(f"{cc}|{region}|{p['name']}")
		if name:
			p["original_name"] = p["name"]
			p["name"] = name
		if region and labels.get(f"{cc}|{region}"):
			p["original_region"] = region
			p["region"] = labels[f"{cc}|{region}"]
