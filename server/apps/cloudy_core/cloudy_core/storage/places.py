"""Offline place names for located photos and videos (GeoNames cities1000, CC BY 4.0, prepared by
`cloudy.sh geo-data` into data/geonames/places.tsv). Coordinates never leave the server.

The table (about 170,000 places, ~25 MB in memory) is loaded only inside the background job that names
items, never in web requests."""

from __future__ import annotations

import math
import os

import frappe
from frappe.utils import cint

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
	frappe.enqueue(
		"cloudy_core.storage.places.assign_pending",
		queue="long",
		job_id="cloudy-places",
		deduplicate=True,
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
	return [{**r, "id": cint(r.id), "population": cint(r.population)} for r in rows]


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
	"""Large cities [name, country, latitude, longitude, population] for map labels without map tiles
	(cached for a day; public GeoNames data)."""
	key = f"cloudy:places:major:{cint(min_population)}"
	cached = frappe.cache.get_value(key)
	if cached is not None:
		return cached
	rows = frappe.db.sql(
		"""select place_name, country, latitude, longitude, population from `tabCloudy Place`
		where population >= %s order by population desc limit 8000""",
		cint(min_population),
	)
	out = [[r[0], r[1], round(float(r[2]), 4), round(float(r[3]), 4), cint(r[4])] for r in rows]
	frappe.cache.set_value(key, out, expires_in_sec=86400)
	return out
