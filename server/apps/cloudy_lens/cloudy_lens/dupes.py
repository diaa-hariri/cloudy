"""Duplicate review: copies of one picture in a library, and similar shots worth stacking.

Immich finds duplicates by the cosine distance of CLIP embeddings alone (default 0.01). Measured on this
model (SigLIP 2) that is both too strict and not strict enough: a JPEG saved at quality 40 lies up to 0.05
from its original, while burst frames and series of screenshots lie between 0.005 and 0.03. Cloudy keeps
Immich's approach for finding candidates (nearest neighbours in the smart-search vector index, per
library and kind, incrementally per new asset) and decides with every signal it already has:

- the pixel signature the clip worker reports (32x32 grey levels of the upright preview): after
  normalising brightness and contrast, re-encoded, resized and colour-adjusted copies differ by at most
  ~0.2 in any 4x4 block, while different shots differ by ~1.5 (a 1 % change already reaches ~0.45);
- the capture time from the camera: two pictures whose camera timestamps differ are two captures (a
  burst), never copies of each other; equal timestamps mark edits of one capture; a small visible
  difference counts as an edit only when a camera original is involved (two screenshots that differ a
  little are two pictures);
- the shape (aspect ratio) and, for videos, the duration;
- the SHA-256 of the files (identical files cannot become two assets of one library: Core stores one).

Candidates come from the nearest embeddings and, so that the vector index (approximate in large
libraries) cannot hide a copy, from two more sources: the same file name in the database (case, extension
and copy suffixes such as " (1)" ignored) and, in large libraries, a close perceptual hash (64-bit dHash).
These only propose pairs: every candidate is judged by `classify` like any other, so two different
pictures with the same name are never grouped.

Each candidate pair gets a level: `exact`, `identical` (same picture, other file, format or compression),
`near` (resized, cropped or lightly edited copy of the same capture), or `similar` (different shots of one
moment: offered for stacking, never for deletion). Pairs persist in `cloudy_lens_dup_pair`; groups are
the connected parts of the duplicate graph (exact, identical, near) and, among the remaining items, of the
similar graph, and persist as `Lens Duplicate Group` rows with their review state, so ids and "review
later" survive new uploads. File names, sizes and dates are shown but never decide anything.

Resolution only ever moves items to the Cloudy trash (30 days), in one transaction, and can be undone for
15 minutes. With one kept copy, its albums, favorite, people and location can be completed from the
others first (conflicts are reported, never overwritten).
"""

from __future__ import annotations

import json
import time
import uuid

import frappe
from cloudy_core import jobs
from cloudy_core.api.router import ApiError
from cloudy_core.apps import when_enabled
from frappe.utils import cint, flt, now_datetime
from rq.timeouts import JobTimeoutException

from cloudy_lens import lens_settings

PAIRS = "cloudy_lens_dup_pair"
SETTINGS_KEY = "cloudy_lens_duplicates"
UNDO_SECONDS = 15 * 60
NEIGHBOURS = 24  # nearest embeddings examined per new item (per library and kind after filtering)
BATCH = (
	25  # items examined, then committed (a long transaction slows every read while workers update the rows)
)
RUN_SECONDS = 15 * 60  # one run's share; the rest is resumed (below the 25-minute job limit, never killed)
# Libraries up to this many items are compared exactly within the owner's own embeddings (about 6 µs per
# embedding compared, so 60 ms per item at the limit); larger ones use the vector index. The index is
# approximate: measured on this server it missed 19 of 3,734 near pairs of the owner's libraries after the
# development site's test churn (0.5 %), 1 of 83 at 30,000 items even freshly built, and its answer was the
# nearest embeddings of every library, filtered afterwards (D-146).
EXACT_LIMIT = 10_000
GROUP_LIMIT = 200  # largest group shown (a bigger component is cut into its nearest members)
LEVELS = ("exact", "identical", "near", "similar")
DUPLICATE_LEVELS = ("exact", "identical", "near")
DEFAULTS = {
	"enabled": True,
	# Pixel signature: largest block difference of a copy (identical), and of a lightly edited copy (near).
	"identical_pixels": 0.25,
	"near_pixels": 0.6,
	# Embedding distance (cosine) up to which a pair is examined as copies, edits and similar shots.
	"copy_distance": 0.06,
	"edit_distance": 0.1,
	"similar_distance": 0.06,
	# Similar shots: taken within this many seconds of each other.
	"similar_seconds": 600,
}
LIMITS = {
	"identical_pixels": (0.05, 1.0),
	"near_pixels": (0.1, 2.0),
	"copy_distance": (0.005, 0.15),
	"edit_distance": (0.01, 0.2),
	"similar_distance": (0.005, 0.15),
	"similar_seconds": (1, 86400),
}


def _invalid(field: str, message: str) -> ApiError:
	return ApiError(400, "validation_error", "Invalid request", errors=[{"field": field, "message": message}])


# --- storage and settings ---------------------------------------------------------------------------------


def ensure_table() -> None:
	"""Candidate pairs (not a DocType: a composite key and nothing to edit by hand). Idempotent."""
	frappe.db.sql_ddl(
		f"""create table if not exists `{PAIRS}` (
			a char(36) character set ascii collate ascii_general_ci not null,
			b char(36) character set ascii collate ascii_general_ci not null,
			owner_user varchar(140) not null,
			level varchar(10) not null,
			distance float not null,
			pixels float null,
			dismissed tinyint not null default 0,
			created datetime(6) not null,
			primary key (a, b),
			key b (b),
			key owner_level (owner_user, level)
		) engine=InnoDB"""
	)


def settings() -> dict:
	raw = frappe.db.get_global(SETTINGS_KEY)
	stored = json.loads(raw) if raw else {}
	return {**DEFAULTS, **{k: v for k, v in stored.items() if k in DEFAULTS}}


def save_settings(changes: dict) -> dict:
	current = settings()
	detect_again = False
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
		detect_again = detect_again or value != current[key]
		current[key] = value
	if current["near_pixels"] < current["identical_pixels"]:
		raise _invalid("near_pixels", "at least the identical threshold")
	lens_settings.save(SETTINGS_KEY, json.dumps(current))
	if detect_again:
		queue()  # new thresholds: examine every item again (review states and dismissals stay)
	return current


# --- queue ------------------------------------------------------------------------------------------------


def queue(user: str | None = None) -> int:
	"""Examine items (again) for duplicates: every item that has an embedding."""
	cond, params = ("and a.owner_user = %(user)s", {"user": user}) if user else ("", {})
	frappe.db.sql(
		f"""update `tabLens Asset` a set a.dup_state = 'pending'
		where a.clip_state = 'done' and a.hidden = 0 and a.locked = 0 {cond}""",
		params,
	)
	count = cint(
		frappe.db.sql(f"select count(*) from `tabLens Asset` a where a.dup_state = 'pending' {cond}", params)[
			0
		][0]
	)
	for (owner,) in frappe.db.sql(
		f"select distinct a.owner_user from `tabLens Asset` a where a.dup_state = 'pending' {cond}", params
	):
		schedule(owner, detect=True)
	return count


def schedule(user: str, detect: bool = False) -> None:
	"""Detection (new embeddings) and grouping run in the background, once per library at a time. Always on the
	long queue: a run examines whatever is pending (up to RUN_SECONDS), so the short queue's 5-minute limit
	killed runs started after a deletion and failed the item in hand (Production 2026-12-17). `detect` is kept
	for callers."""
	jobs.enqueue_once(
		"cloudy_lens.dupes.run",
		f"cloudy-dupes-{user}",
		queue="long",
		enqueue_after_commit=True,
		user=user,
	)


def run(user: str) -> dict:
	"""Background job: examine pending items of one library, then regroup it. One run per library at a
	time (a database lock), so two runs never build the same groups twice."""
	lock = f"cloudy-dupes:{user}"[:64]
	if not frappe.db.sql("select get_lock(%s, 120)", lock)[0][0]:
		schedule(user)  # still busy after two minutes: try again later
		return {"examined": 0, "groups": None}
	try:
		examined, started = 0, time.monotonic()
		while settings()["enabled"]:
			n = detect(user)
			frappe.db.commit()  # every batch is kept, whatever happens to the run
			examined += n
			if n < BATCH:
				break
			if time.monotonic() - started > RUN_SECONDS:
				_log(user, examined, started, "paused (resumed within 10 minutes)")
				return {"examined": examined, "groups": None}
		groups = regroup(user)
		frappe.db.commit()
		if examined:
			_log(user, examined, started, f"done, {groups} groups")
		return {"examined": examined, "groups": groups}
	except frappe.QueryDeadlockError:
		# A worker report or the owner changed one of these rows meanwhile: start over a little later.
		frappe.db.rollback()
		schedule(user)
		return {"examined": 0, "groups": None}
	finally:
		frappe.db.sql("select release_lock(%s)", lock)


def _log(user: str, examined: int, started: float, state: str) -> None:
	left = frappe.db.sql(
		"select count(*) from `tabLens Asset` where owner_user = %s and dup_state = 'pending'", user
	)[0][0]
	frappe.logger("cloudy").info(
		f"dupes_progress examined={examined} pending={left} seconds={time.monotonic() - started:.0f} {state}"
	)


@when_enabled("lens")
def resume() -> None:
	"""Scheduler (every 10 minutes): libraries with items still to examine get a run; a running one is not
	queued twice (one job per library) and two never run at once (database lock)."""
	if not settings()["enabled"]:
		return
	for (user,) in frappe.db.sql(
		"select distinct owner_user from `tabLens Asset` where dup_state = 'pending' and trashed = 0"
	):
		schedule(user, detect=True)


def forget_assets(asset_ids: list[str]) -> None:
	"""An item deleted for good: its pairs go (its group is updated at the next regrouping)."""
	if asset_ids:
		ids = tuple(asset_ids)
		frappe.db.sql(f"delete from `{PAIRS}` where a in %s or b in %s", (ids, ids))


# --- detection --------------------------------------------------------------------------------------------


def _signature(raw):
	import numpy as np

	if not raw or len(raw) != 1024:
		return None
	g = np.frombuffer(bytes(raw), dtype=np.uint8).astype(np.float32).reshape(32, 32)
	return (g - g.mean()) / (g.std() + 4.0)  # brightness and contrast do not count


def pixel_difference(sa, sb) -> float | None:
	"""Largest mean difference of a 4x4 block between two normalised signatures (0 = same picture)."""
	import numpy as np

	if sa is None or sb is None:
		return None
	return float(np.abs(sa - sb).reshape(8, 4, 8, 4).mean(axis=(1, 3)).max())


def _same_shape(a, b) -> bool:
	ra, rb = cint(a.width) / max(1, cint(a.height)), cint(b.width) / max(1, cint(b.height))
	return bool(a.width and b.width) and abs(ra - rb) <= 0.01 * max(ra, rb)


def classify(a, b, distance: float, pixels: float | None, s: dict) -> str | None:
	"""The level of a candidate pair (see the module docstring), or None."""
	if a.sha256 and a.sha256 == b.sha256:
		return "exact"
	if a.kind != b.kind:
		return None
	camera = a.taken_source == "metadata" and b.taken_source == "metadata"
	camera_any = a.taken_source == "metadata" or b.taken_source == "metadata"
	apart = abs((a.taken_at - b.taken_at).total_seconds()) if a.taken_at and b.taken_at else 1e9
	two_captures = camera and apart >= 1  # a burst: copies keep their capture time
	one_capture = camera and apart < 1
	shape = _same_shape(a, b)
	if a.kind == "video":
		da, db = flt(a.duration), flt(b.duration)
		same_length = da > 0 and db > 0 and abs(da - db) <= max(0.5, 0.01 * max(da, db))
		if same_length and shape and not two_captures and pixels is not None:
			if distance <= s["copy_distance"] and pixels <= s["identical_pixels"]:
				return "identical"
			if distance <= s["copy_distance"] and pixels <= s["near_pixels"]:
				return "near"
	elif not two_captures:
		if shape and pixels is not None:
			if distance <= s["copy_distance"] and pixels <= s["identical_pixels"]:
				return "identical"
			# A visible but small difference is an edited copy only when a camera original is involved;
			# between two files without camera data (screenshots, saved images) it is usually a new picture.
			if distance <= s["copy_distance"] and pixels <= s["near_pixels"] and camera_any:
				return "near"
		if one_capture and distance <= s["edit_distance"]:
			return "near"  # an edit (crop, rotation, strong colour change) of the same capture
	if distance <= s["similar_distance"] and apart <= s["similar_seconds"]:
		return "similar"
	return None


ROW_FIELDS = (
	"a.name, a.owner_user, a.kind, a.width, a.height, a.duration, a.sha256, a.taken_at, a.taken_source, a.stack,"
	" a.filename, a.phash"
)
NAME_CANDIDATES = 24  # same-name items examined per new item
PHASH_BITS = 8  # of 64: re-encoded and resized copies differ by a few bits, other pictures by ~32
_COPY_SUFFIX = None


def stem_key(filename: str | None) -> str:
	"""A file name as copies of one file share it: Unicode-normalised, case-folded, without the extension
	and without copy suffixes (" (1)", " copy", " - Copie 2", "-1")."""
	import re
	import unicodedata

	global _COPY_SUFFIX
	if _COPY_SUFFIX is None:
		_COPY_SUFFIX = re.compile(
			r"(\s*\(\d{1,3}\)|\s*[-_]?\s*(copy|copie|kopie|copia)(\s*\d{1,3})?|-\d{1,2})$", re.IGNORECASE
		)
	name = unicodedata.normalize("NFC", (filename or "").strip()).casefold()
	stem = name.rsplit(".", 1)[0] if "." in name.strip(".") else name
	previous = None
	while stem and stem != previous:  # "IMG_1 (1) copy" loses both
		previous, stem = stem, _COPY_SUFFIX.sub("", stem).strip()
	return stem


def name_candidates(a, user: str) -> list[str]:
	"""The owner's items of the same kind whose database file name matches this one's (a candidate only)."""
	key = stem_key(a.filename)
	if len(key) < 3:
		return []
	prefix = key[:24].replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
	rows = frappe.db.sql(
		"""select name, filename from `tabLens Asset`
		where owner_user = %s and filename like %s and name <> %s and kind = %s
			and trashed = 0 and hidden = 0 and locked = 0
		limit 500""",
		(user, prefix, a.name, a.kind),
	)
	return [name for name, filename in rows if stem_key(filename) == key][:NAME_CANDIDATES]


def phash_candidates(a, user: str) -> list[str]:
	"""The owner's items whose perceptual hash is within PHASH_BITS of this one's (large libraries)."""
	import re

	if not a.phash or not re.fullmatch(r"[0-9a-f]{16}", a.phash):
		return []
	return [
		r[0]
		for r in frappe.db.sql(
			"""select name from `tabLens Asset`
			where owner_user = %(user)s and name <> %(asset)s and kind = %(kind)s and phash is not null
				and trashed = 0 and hidden = 0 and locked = 0
				and bit_count(cast(conv(phash, 16, 10) as unsigned) ^ cast(conv(%(phash)s, 16, 10) as unsigned)) <= %(bits)s
			limit %(k)s""",
			{
				"user": user,
				"asset": a.name,
				"kind": a.kind,
				"phash": a.phash,
				"bits": PHASH_BITS,
				"k": NEIGHBOURS,
			},
		)
	]


def _distances(asset: str, others: list[str]) -> list:
	"""Cosine distances from this item's embedding to the given items' (those that have one)."""
	from cloudy_lens import clip

	if not others:
		return []
	return frappe.db.sql(
		f"""select c.asset, vec_distance_cosine(c.embedding, q.e) as distance
		from `{clip.TABLE}` c ignore index (embedding)
		join (select embedding as e from `{clip.TABLE}` where asset = %(asset)s) q
		where c.asset in %(others)s""",
		{"asset": asset, "others": tuple(others)},
		as_dict=True,
	)


def _exact_neighbours(asset: str, user: str, reach: float) -> list:
	"""The owner's embeddings within `reach` of this item, nearest first, compared one by one (no index):
	exact, and independent of every other library."""
	from cloudy_lens import clip

	return frappe.db.sql(
		f"""select c.asset, vec_distance_cosine(c.embedding, q.e) as distance
		from `{clip.TABLE}` c ignore index (embedding)
		join (select embedding as e from `{clip.TABLE}` where asset = %(asset)s) q
		where c.owner_user = %(user)s and c.asset <> %(asset)s
		having distance <= %(reach)s order by distance limit %(k)s""",
		{"asset": asset, "user": user, "k": NEIGHBOURS * 4, "reach": reach},
		as_dict=True,
	)


def _indexed_neighbours(asset: str, user: str, reach: float) -> list:
	"""Large libraries: the vector index answers the nearest embeddings overall; other libraries and kinds
	are filtered afterwards, so ask for more than needed."""
	from cloudy_lens import clip

	return frappe.db.sql(
		f"""select n.asset, n.distance from (
			select c.asset, c.owner_user, vec_distance_cosine(c.embedding,
				(select embedding from `{clip.TABLE}` where asset = %(asset)s)) as distance
			from `{clip.TABLE}` c
			order by vec_distance_cosine(c.embedding, (select embedding from `{clip.TABLE}` where asset = %(asset)s))
			limit %(k)s) n
		where n.owner_user = %(user)s and n.asset <> %(asset)s and n.distance <= %(reach)s""",
		{"asset": asset, "user": user, "k": NEIGHBOURS * 4, "reach": reach},
		as_dict=True,
	)


def detect(user: str, limit: int = BATCH) -> int:
	"""Examine up to `limit` pending items of a library against their nearest neighbours."""
	from cloudy_lens import clip

	s = settings()
	pending = frappe.db.sql(
		f"""select {ROW_FIELDS}, c.signature from `tabLens Asset` a join `{clip.TABLE}` c on c.asset = a.name
		where a.owner_user = %s and a.dup_state = 'pending' and a.trashed = 0 and a.hidden = 0 and a.locked = 0
		order by a.taken_at desc limit %s""",
		(user, limit),
		as_dict=True,
	)
	reach = max(s["copy_distance"], s["edit_distance"], s["similar_distance"])
	now = now_datetime()
	exact = (
		pending
		and frappe.db.sql(f"select count(*) from `{clip.TABLE}` where owner_user = %s", user)[0][0]
		<= EXACT_LIMIT
	)
	for a in pending:
		try:
			_examine(a, user, s, reach, exact, now)
		except frappe.QueryDeadlockError, frappe.QueryTimeoutError, JobTimeoutException:
			raise  # the run stops; the item stays pending for the next one
		except Exception:  # one unreadable item never blocks the others or loops
			frappe.db.rollback(save_point="dupes_item")
			frappe.logger("cloudy").exception(f"dupes_item_failed asset={a.name}")
			frappe.db.set_value("Lens Asset", a.name, "dup_state", "failed", update_modified=False)
	return len(pending)


def _examine(a, user: str, s: dict, reach: float, exact: bool, now) -> None:
	"""Compare one item with its nearest neighbours and replace its candidate pairs."""
	from cloudy_lens import clip

	frappe.db.savepoint("dupes_item")
	near = (_exact_neighbours(a.name, user, reach) if exact else _indexed_neighbours(a.name, user, reach))[
		:NEIGHBOURS
	]
	seen = {n.asset for n in near}
	extra = [x for x in name_candidates(a, user) if x not in seen]
	if not exact:  # the index is approximate: a close perceptual hash proposes more
		extra += [x for x in phash_candidates(a, user) if x not in seen and x not in extra]
	near += _distances(a.name, extra)
	levels: dict[str, tuple] = {}
	if near:
		others = frappe.db.sql(
			f"""select {ROW_FIELDS}, c.signature from `tabLens Asset` a join `{clip.TABLE}` c on c.asset = a.name
			where a.name in %s and a.kind = %s and a.owner_user = %s and a.trashed = 0 and a.hidden = 0 and a.locked = 0""",
			(tuple(n.asset for n in near), a.kind, user),
			as_dict=True,
		)
		by_id = {o.name: o for o in others}
		sig_a = _signature(a.signature)
		for n in near:
			b = by_id.get(n.asset)
			if not b:
				continue
			pixels = pixel_difference(sig_a, _signature(b.signature))
			level = classify(a, b, flt(n.distance), pixels, s)
			if level:
				levels[b.name] = (level, flt(n.distance), pixels)
	# Replace this item's pairs; a pair the owner dismissed stays dismissed.
	dismissed = {
		(x, y)
		for x, y in frappe.db.sql(
			f"select a, b from `{PAIRS}` where (a = %s or b = %s) and dismissed = 1", (a.name, a.name)
		)
	}
	frappe.db.sql(f"delete from `{PAIRS}` where (a = %s or b = %s) and dismissed = 0", (a.name, a.name))
	for other, (level, distance, pixels) in levels.items():
		x, y = sorted((a.name, other))
		if (x, y) in dismissed:
			frappe.db.sql(
				f"update `{PAIRS}` set level = %s, distance = %s, pixels = %s where a = %s and b = %s",
				(level, distance, pixels, x, y),
			)
			continue
		frappe.db.sql(
			f"""insert into `{PAIRS}` (a, b, owner_user, level, distance, pixels, dismissed, created)
			values (%s, %s, %s, %s, %s, %s, 0, %s)""",
			(x, y, user, level, distance, pixels, now),
		)
	frappe.db.set_value("Lens Asset", a.name, "dup_state", "done", update_modified=False)


# --- groups -----------------------------------------------------------------------------------------------


def _components(nodes: set[str], edges: list[tuple[str, str]]) -> list[list[str]]:
	parent: dict[str, str] = {}

	def find(x: str) -> str:
		while parent.setdefault(x, x) != x:
			parent[x] = parent[parent[x]]
			x = parent[x]
		return x

	for x, y in edges:
		if x in nodes and y in nodes:
			parent[find(x)] = find(y)
	groups: dict[str, list[str]] = {}
	for x in parent:
		groups.setdefault(find(x), []).append(x)
	return [g for g in groups.values() if len(g) > 1]


def regroup(user: str) -> int:
	"""Rebuild a library's groups from its pairs, keeping each group's id and review state where its
	members carry on. Items in the trash or hidden take no part; nor do pairs inside one stack or pairs
	the owner dismissed ("keep both", "not duplicates")."""
	all_pairs = frappe.db.sql(
		f"select a, b, level, dismissed from `{PAIRS}` where owner_user = %s", user, as_dict=True
	)
	candidates = {x for p in all_pairs for x in (p.a, p.b)}
	candidates.update(
		frappe.get_all("Lens Asset", filters={"owner_user": user, "dup_group": ["is", "set"]}, pluck="name")
	)
	live: dict = {}
	ids = sorted(candidates)
	for i in range(0, len(ids), 1000):
		for r in frappe.db.sql(
			"""select name, taken_at, stack, dup_group from `tabLens Asset`
			where name in %s and owner_user = %s and trashed = 0 and hidden = 0 and locked = 0""",
			(tuple(ids[i : i + 1000]), user),
			as_dict=True,
		):
			live[r.name] = r
	pairs = [p for p in all_pairs if not p.dismissed]
	usable = [
		p
		for p in pairs
		if p.a in live and p.b in live and not (live[p.a].stack and live[p.a].stack == live[p.b].stack)
	]
	nodes = set(live)
	dup = _components(nodes, [(p.a, p.b) for p in usable if p.level in DUPLICATE_LEVELS])
	in_dup = {x for g in dup for x in g}
	sim = _components(nodes - in_dup, [(p.a, p.b) for p in usable])
	wanted = [("duplicate", g) for g in dup] + [("similar", g) for g in sim]

	existing = {
		r.name: r
		for r in frappe.db.sql(
			"""select name, level, state, creation from `tabLens Duplicate Group`
			where owner_user = %s and state in ('open', 'skipped')""",
			user,
			as_dict=True,
		)
	}
	used: set[str] = set()
	assign: dict[str, str] = {}
	for level, members in sorted(wanted, key=lambda w: -len(w[1])):
		members = sorted(members, key=lambda x: (live[x].taken_at, x))[:GROUP_LIMIT]
		votes: dict[str, int] = {}
		for x in members:
			g = live[x].dup_group
			if g in existing and g not in used and existing[g].level == level:
				votes[g] = votes.get(g, 0) + 1
		gid = max(votes, key=lambda g: (votes[g], -existing[g].creation.timestamp())) if votes else None
		earliest = live[members[0]].taken_at
		if gid:
			used.add(gid)
			before = {x for x in members if live[x].dup_group == gid}
			values = {"size": len(members), "taken_at": earliest}
			if existing[gid].state == "skipped" and len(before) < len(members):
				values["state"] = "open"  # something new joined a group set aside for later
			frappe.db.set_value("Lens Duplicate Group", gid, values, update_modified=False)
		else:
			gid = str(uuid.uuid4())
			frappe.get_doc(
				{
					"doctype": "Lens Duplicate Group",
					"name": gid,
					"owner_user": user,
					"level": level,
					"state": "open",
					"size": len(members),
					"taken_at": earliest,
				}
			).db_insert()
			used.add(gid)
		for x in members:
			assign[x] = gid
	# Groups nothing maps to any more (resolved elsewhere, items trashed or deleted) disappear.
	gone = [g for g in existing if g not in used]
	if gone:
		frappe.db.delete("Lens Duplicate Group", {"name": ["in", gone]})
	changes: dict[str | None, list[str]] = {}
	for x, row in live.items():
		target = assign.get(x)
		if row.dup_group != target:
			changes.setdefault(target, []).append(x)
	for target, ids in changes.items():
		for i in range(0, len(ids), 500):
			frappe.db.sql(
				"update `tabLens Asset` set dup_group = %s where name in %s",
				(target, tuple(ids[i : i + 500])),
			)
	# Trashed or hidden members leave their group.
	frappe.db.sql(
		"""update `tabLens Asset` set dup_group = null
		where owner_user = %s and dup_group is not null and (trashed = 1 or hidden = 1 or locked = 1)""",
		user,
	)
	return len(used)


# --- reading ----------------------------------------------------------------------------------------------


def _exif(blobs: set[str]) -> dict[str, dict]:
	if not blobs:
		return {}
	rows = frappe.db.sql(
		"""select name, exif, camera_make, camera_model, lens_model, latitude, longitude, place_name,
			place_region, place_country, taken_offset, playback
		from `tabCloudy Media Item` where name in %s""",
		(tuple(blobs),),
		as_dict=True,
	)
	out = {}
	for r in rows:
		try:
			r["tags"] = json.loads(r.exif) if r.exif else None
		except ValueError:
			r["tags"] = None
		out[r.name] = r
	return out


def _members(user: str, group_ids: list[str]) -> dict[str, list]:
	from cloudy_lens import lens

	if not group_ids:
		return {}
	rows = frappe.db.sql(
		f"""select {lens.ASSET_FIELDS}, dup_group, source from `tabLens Asset`
		where owner_user = %s and dup_group in %s and trashed = 0 and hidden = 0 and locked = 0
		order by taken_at, name""",
		(user, tuple(group_ids)),
		as_dict=True,
	)
	out: dict[str, list] = {}
	for r in rows:
		out.setdefault(r.dup_group, []).append(r)
	return out


def _relations(user: str, ids: list[str]) -> dict[str, dict]:
	"""Albums, named people, public links and motion parts of the given items."""
	if not ids:
		return {}
	t = tuple(ids)
	rel = {i: {"albums": [], "people": [], "faces": 0, "links": 0, "motion_size": 0} for i in ids}
	for r in frappe.db.sql(
		"""select i.asset, al.name as id, al.title, al.owner_user = %s as own,
			exists (select 1 from `tabLens Album Share` sh where sh.album = al.name) as shared
		from `tabLens Album Item` i join `tabLens Album` al on al.name = i.album
		where i.asset in %s and (al.owner_user = %s or exists (select 1 from `tabLens Album Share` sh
			where sh.album = al.name and sh.user = %s)) order by al.title""",
		(user, t, user, user),
		as_dict=True,
	):
		rel[r.asset]["albums"].append(
			{"id": r.id, "title": r.title, "own": bool(r.own), "shared": bool(r.shared)}
		)
	for r in frappe.db.sql(
		"""select f.asset, f.person, p.label, f.x1, f.y1, f.x2, f.y2
		from `tabLens Face` f left join `tabLens Person` p on p.name = f.person
		where f.asset in %s and f.owner_user = %s and f.rejected = 0""",
		(t, user),
		as_dict=True,
	):
		rel[r.asset]["faces"] += 1
		if r.person and r.label:
			rel[r.asset]["people"].append({"id": r.person, "name": r.label})
	for r in frappe.db.sql(
		"""select target_id, count(*) as n from `tabCloudy Share Link`
		where target_type = 'lens_asset' and target_id in %s and revoked_at is null group by target_id""",
		(t,),
		as_dict=True,
	):
		rel[r.target_id]["links"] = cint(r.n)
	for r in frappe.db.sql(
		"""select p.name as photo, m.size from `tabLens Asset` p join `tabLens Asset` m on m.name = p.live_video
		where p.name in %s""",
		(t,),
		as_dict=True,
	):
		rel[r.photo]["motion_size"] = cint(r.size)
	for v in rel.values():
		seen = set()
		v["people"] = [p for p in v["people"] if not (p["id"] in seen or seen.add(p["id"]))]
	return rel


def _shared_blobs(blobs: set[str]) -> set[str]:
	"""Stored content another reference still uses (another library, Drive): trashing frees nothing."""
	if not blobs:
		return set()
	return {
		r[0]
		for r in frappe.db.sql(
			"select `blob` from `tabCloudy Object Ref` where `blob` in %s group by `blob` having count(*) > 1",
			(tuple(blobs),),
		)
	}


def _location(r, m) -> dict | None:
	from cloudy_lens import geo

	where = geo.location(r, m)
	if where["latitude"] is None:
		return None
	return {
		"latitude": where["latitude"],
		"longitude": where["longitude"],
		"place": where["place"],
		"source": where["location_source"],
	}


EDITORS = (
	"photoshop",
	"lightroom",
	"snapseed",
	"gimp",
	"affinity",
	"pixelmator",
	"vsco",
	"picsart",
	"canva",
	"facetune",
	"luminar",
	"capture one",
	"darktable",
	"photos",
	"instagram",
)


def _origin(r, m) -> tuple[str, str | None]:
	"""camera (unedited camera file), edited (named editing software) or export (no camera metadata:
	messaging apps, screenshots, downloads), with the software when known. The camera fields come with
	the thumbnails; the software only with the full metadata (read later, at low priority)."""
	m = m or {}
	tags = m.get("tags") or {}
	software = str(tags.get("software") or tags.get("history_software") or tags.get("creator_tool") or "")
	has_camera = bool(
		tags.get("make") or tags.get("model") or m.get("camera_make") or m.get("camera_model")
	) and (r.taken_source == "metadata")
	soft = software.lower()
	if software and any(e in soft for e in EDITORS) and not soft.startswith(("ios", "android")):
		return "edited", software[:60]
	if has_camera:
		return "camera", software[:60] or None
	return "export", software[:60] or None


FORMAT_RANK = {
	"dng": 5,
	"raw": 5,
	"heic": 4,
	"heif": 4,
	"avif": 4,
	"png": 3,
	"tiff": 3,
	"jpeg": 3,
	"webp": 2,
	"gif": 1,
	"bmp": 1,
}


def _format(content_type: str, tags: dict | None) -> str:
	ft = str((tags or {}).get("file_type") or "").lower()
	if ft:
		return {"jpg": "jpeg", "tif": "tiff"}.get(ft, ft)
	return (content_type or "").split("/")[-1].replace("x-adobe-", "").lower()


def _facts(r, m, rel: dict) -> dict:
	tags = (m or {}).get("tags") or {}
	origin, software = _origin(r, m)
	pixels = cint(r.width) * cint(r.height)
	return {
		"pixels": pixels,
		"origin": origin,
		"software": software,
		"format": _format(r.content_type, tags),
		"quality": flt(tags.get("jpeg_quality")) or None,
		"metadata": len([v for v in tags.values() if v not in (None, "")]),
		"live": bool(r.live_video),
		"albums": len(rel["albums"]),
		"favorite": bool(r.favorite),
		"people": len(rel["people"]),
		"located": _location(r, m) is not None,
		"size": cint(r.size),
		"bpp": cint(r.size) * 8 / pixels if pixels else 0,
		"uploaded": r.creation,
	}


def recommend(members: list, facts: dict[str, dict], level: str) -> tuple[list[str], dict[str, list[str]]]:
	"""The copies to keep (one for duplicates, all for similar shots) and why. Copies are compared factor by
	factor in order of importance; a factor decides only when it separates them clearly, so a larger file
	never wins by size alone (size breaks ties between otherwise equal copies)."""
	if level == "similar":
		return [r.name for r in members], {}
	pool = [r.name for r in members]
	reasons: dict[str, list[str]] = {x: [] for x in pool}
	origin_rank = {"camera": 2, "edited": 1, "export": 0}

	def narrow(key, better, reason):
		nonlocal pool
		best = max(key(facts[x]) for x in pool)
		keep = [x for x in pool if better(key(facts[x]), best)]
		if 0 < len(keep) < len(pool):
			for x in keep:
				reasons[x].append(reason)
			pool = keep

	narrow(lambda f: f["pixels"], lambda v, best: v >= 0.95 * best, "resolution")
	narrow(lambda f: origin_rank[f["origin"]], lambda v, best: v == best, "original")
	narrow(lambda f: int(f["live"]), lambda v, best: v == best, "live")
	narrow(lambda f: FORMAT_RANK.get(f["format"], 2), lambda v, best: v == best, "format")
	narrow(lambda f: f["quality"] or 0, lambda v, best: v >= best - 2, "quality")
	narrow(lambda f: f["metadata"], lambda v, best: v >= best - 2, "metadata")
	narrow(
		lambda f: f["albums"] + f["people"] + int(f["favorite"]) + int(f["located"]),
		lambda v, best: v == best,
		"relations",
	)
	narrow(lambda f: f["size"], lambda v, best: v == best, "size")
	keep = sorted(pool, key=lambda x: facts[x]["uploaded"])[0]
	return [keep], {keep: reasons[keep] or ["equal"]}


def _summary(level: str, members: list, facts: dict, shared: set[str], rel: dict) -> dict:
	keep, _ = recommend(members, facts, level)
	trash = [r for r in members if r.name not in keep]
	return {
		"keep": keep,
		"trash_count": len(trash) if level != "similar" else 0,
		"reclaimable": 0
		if level == "similar"
		else sum(cint(r.size) + rel[r.name]["motion_size"] for r in trash if r.blob not in shared),
	}


def overview(user: str, level: str = "duplicate") -> dict:
	"""Groups to review (open first, then those set aside), with what the recommendation would free."""
	from cloudy_lens import lens

	groups = frappe.db.sql(
		"""select name, level, state, size, taken_at from `tabLens Duplicate Group`
		where owner_user = %s and level = %s and state in ('open', 'skipped')
		order by state = 'skipped', taken_at desc, name""",
		(user, level),
		as_dict=True,
	)
	members = _members(user, [g.name for g in groups])
	all_rows = [r for rows in members.values() for r in rows]
	exif = _exif({r.blob for r in all_rows if r.blob})
	rel = _relations(user, [r.name for r in all_rows])
	shared = _shared_blobs({r.blob for r in all_rows if r.blob})
	thumbs = {v["id"]: v["thumb"] for v in lens.views(all_rows, user)} if all_rows else {}
	out = []
	for g in groups:
		rows = members.get(g.name, [])
		if len(rows) < 2:
			continue  # waiting for the next regrouping (an item went to the trash)
		facts = {r.name: _facts(r, exif.get(r.blob), rel[r.name]) for r in rows}
		s = _summary(g.level, rows, facts, shared, rel)
		out.append(
			{
				"id": g.name,
				"level": g.level,
				"state": g.state,
				"count": len(rows),
				"taken_at": g.taken_at,
				"thumbs": [thumbs.get(r.name) for r in rows[:4]],
				"kinds": sorted({r.kind for r in rows}),
				**s,
			}
		)
	counts = dict(
		frappe.db.sql(
			"""select concat(level, ':', state), count(*) from `tabLens Duplicate Group`
			where owner_user = %s group by level, state""",
			user,
		)
	)
	pending = cint(
		frappe.db.sql(
			"""select count(*) from `tabLens Asset` where owner_user = %s and trashed = 0 and hidden = 0 and locked = 0
			and (dup_state = 'pending' or clip_state in ('pending', 'processing'))""",
			user,
		)[0][0]
	)
	return {
		"groups": out,
		"counts": {k: cint(v) for k, v in counts.items()},
		"pending": pending,
		"enabled": settings()["enabled"],
	}


def _group(user: str, group_id: str, lock: bool = False):
	rows = frappe.db.sql(
		"""select name, level, state, size, taken_at from `tabLens Duplicate Group`
		where name = %s and owner_user = %s"""
		+ (" for update" if lock else ""),
		(group_id, user),
		as_dict=True,
	)
	if not rows:
		raise ApiError(404, "not_found", "Not found")
	return rows[0]


def detail(user: str, group_id: str) -> dict:
	"""A group with everything needed to compare its items and to preview a resolution."""
	from cloudy_lens import clip, lens

	g = _group(user, group_id)
	rows = _members(user, [g.name]).get(g.name, [])
	if len(rows) < 2 or g.state not in ("open", "skipped"):
		raise ApiError(404, "not_found", "Not found")
	exif = _exif({r.blob for r in rows if r.blob})
	rel = _relations(user, [r.name for r in rows])
	shared = _shared_blobs({r.blob for r in rows if r.blob})
	facts = {r.name: _facts(r, exif.get(r.blob), rel[r.name]) for r in rows}
	keep, reasons = recommend(rows, facts, g.level)
	views = {v["id"]: v for v in lens.views(rows, user)}
	best = keep[0]
	# Similarity of every item to the recommended one: embedding distance and pixel difference.
	emb = {
		r.asset: r
		for r in frappe.db.sql(
			f"""select asset, vec_distance_cosine(embedding, (select embedding from `{clip.TABLE}` where asset = %s)) as distance,
				signature from `{clip.TABLE}` where asset in %s""",
			(best, tuple(r.name for r in rows)),
			as_dict=True,
		)
	}
	ref_sig = _signature(emb[best].signature) if best in emb else None
	pair_levels = {
		(p.a, p.b): p.level
		for p in frappe.db.sql(
			f"select a, b, level from `{PAIRS}` where a in %s and b in %s",
			(tuple(r.name for r in rows), tuple(r.name for r in rows)),
			as_dict=True,
		)
	}
	items = []
	for r in rows:
		m = exif.get(r.blob) or {}
		tags = m.get("tags") or {}
		f = facts[r.name]
		e = emb.get(r.name)
		pixels = pixel_difference(ref_sig, _signature(e.signature)) if e is not None else None
		match = None
		if r.name != best:
			x, y = sorted((best, r.name))
			match = pair_levels.get((x, y))
			if match is None and e is not None:
				match = (
					classify(next(o for o in rows if o.name == best), r, flt(e.distance), pixels, settings())
					or g.level
				)
		items.append(
			{
				**views[r.name],
				"source": (r.source or "").split(":")[0] or None,
				"sha256": r.sha256,
				"uploaded_at": r.creation,
				"taken_source": r.taken_source,
				"taken_offset": m.get("taken_offset"),
				"camera": {
					"make": m.get("camera_make"),
					"model": m.get("camera_model"),
					"lens": m.get("lens_model"),
				},
				"exif": tags,
				"exif_ready": m.get("tags") is not None,
				"location": _location(r, m or None),
				"origin": f["origin"],
				"software": f["software"],
				"format": f["format"],
				"albums": rel[r.name]["albums"],
				"people": rel[r.name]["people"],
				"faces": rel[r.name]["faces"],
				"links": rel[r.name]["links"],
				"motion_size": rel[r.name]["motion_size"],
				"frees": 0 if r.blob in shared else cint(r.size) + rel[r.name]["motion_size"],
				"similarity": {
					"distance": round(flt(e.distance), 4) if e is not None else None,
					"pixels": round(pixels, 3) if pixels is not None else None,
					"match": "self" if r.name == best else match,
				},
				"recommended": r.name in keep,
				"reasons": reasons.get(r.name, []),
			}
		)
	position = frappe.db.sql(
		"""select count(*) from `tabLens Duplicate Group` where owner_user = %s and level = %s
		and state in ('open', 'skipped')""",
		(user, g.level),
	)[0][0]
	return {
		"id": g.name,
		"level": g.level,
		"state": g.state,
		"items": items,
		"recommended": keep,
		"total": cint(position),
	}


# --- resolution -------------------------------------------------------------------------------------------


def _undo_key(token: str) -> str:
	return f"cloudy:dupes:undo:{token}"


def _merge_plan(user: str, keeper, others: list, choose_location: str | None) -> dict:
	"""What the kept copy would receive from the others, and what cannot be merged automatically."""
	from cloudy_lens import lens

	rel = _relations(user, [keeper.name] + [o.name for o in others])
	exif = _exif({r.blob for r in [keeper, *others] if r.blob})
	have = {a["id"] for a in rel[keeper.name]["albums"]}
	albums = []
	for o in others:
		for a in rel[o.name]["albums"]:
			if a["id"] not in have and a["id"] not in {x["id"] for x in albums}:
				albums.append({**a, "allowed": lens._can_add(a["id"], user)})
	favorite = not keeper.favorite and any(o.favorite for o in others)
	conflicts = []
	location = None
	keeper_loc = _location(keeper, exif.get(keeper.blob))
	if not keeper_loc:
		found = {}
		for o in others:
			loc = _location(o, exif.get(o.blob))
			if loc:
				found[o.name] = loc
		distinct = {(round(v["latitude"], 4), round(v["longitude"], 4)) for v in found.values()}
		if choose_location and choose_location in found:
			location = {"from": choose_location, **found[choose_location]}
		elif len(distinct) == 1:
			first = next(iter(found))
			location = {"from": first, **found[first]}
		elif len(distinct) > 1:
			conflicts.append({"field": "location", "options": [{"from": k, **v} for k, v in found.items()]})
	# Named faces: matched to the kept copy's faces by position (same picture, same place in the frame).
	faces = frappe.db.sql(
		"""select name, asset, person, x1, y1, x2, y2 from `tabLens Face`
		where asset in %s and owner_user = %s and rejected = 0""",
		(tuple([keeper.name] + [o.name for o in others]), user),
		as_dict=True,
	)
	from cloudy_lens import faces as face_mod

	people, unmatched = [], []
	kept_faces = [f for f in faces if f.asset == keeper.name]
	kept_people = {f.person for f in kept_faces if f.person}
	for f in faces:
		if f.asset == keeper.name or not f.person or f.person in kept_people:
			continue
		box = (flt(f.x1), flt(f.y1), flt(f.x2), flt(f.y2))
		best = max(
			kept_faces,
			key=lambda k: face_mod._iou(box, (flt(k.x1), flt(k.y1), flt(k.x2), flt(k.y2))),
			default=None,
		)
		iou = face_mod._iou(box, (flt(best.x1), flt(best.y1), flt(best.x2), flt(best.y2))) if best else 0
		label = frappe.db.get_value("Lens Person", f.person, "label")
		if best is not None and iou > 0.5 and not best.person:
			if best.name not in {p["face"] for p in people}:
				people.append({"face": best.name, "person": f.person, "name": label})
		elif best is not None and iou > 0.5 and best.person != f.person:
			conflicts.append(
				{
					"field": "person",
					"name": label,
					"kept": frappe.db.get_value("Lens Person", best.person, "label"),
				}
			)
		else:
			unmatched.append({"person": f.person, "name": label})
	links = sum(rel[o.name]["links"] for o in others)
	covers = frappe.get_all(
		"Lens Album",
		filters={"cover_asset": ["in", [o.name for o in others]], "owner_user": user},
		pluck="name",
	)
	return {
		"albums": albums,
		"favorite": favorite,
		"location": location,
		"people": people,
		"unmatched_people": [dict(t) for t in {tuple(sorted(u.items())) for u in unmatched}],
		"conflicts": conflicts,
		"links": links,
		"album_covers": covers,
	}


def preview(
	user: str, group_id: str, keep: list[str], trash: list[str], location_from: str | None = None
) -> dict:
	g = _group(user, group_id)
	rows = _members(user, [g.name]).get(g.name, [])
	by_id = {r.name: r for r in rows}
	_check_split(by_id, keep, trash)
	plan = None
	if len(keep) == 1 and trash:
		plan = _merge_plan(user, by_id[keep[0]], [by_id[x] for x in trash], location_from)
	shared = _shared_blobs({by_id[x].blob for x in trash if by_id[x].blob})
	rel = _relations(user, trash)
	return {
		"keep": len(keep),
		"trash": len(trash),
		"motion_parts": sum(1 for x in trash if by_id[x].live_video),
		"frees": sum(
			cint(by_id[x].size) + rel[x]["motion_size"] for x in trash if by_id[x].blob not in shared
		),
		"merge": plan,
	}


def _check_split(by_id: dict, keep: list[str], trash: list[str]) -> None:
	if set(keep) & set(trash):
		raise _invalid("keep", "an item cannot be both kept and trashed")
	if set(keep) | set(trash) != set(by_id) or len(keep) + len(trash) != len(by_id):
		raise ApiError(409, "group_changed", "The group changed; review it again")


def resolve(
	user: str,
	group_id: str,
	keep: list[str],
	trash: list[str],
	merge: bool = True,
	stack: bool = False,
	location_from: str | None = None,
	trash_all: bool = False,
	outcome: str = "resolved",
) -> dict:
	"""Apply one decision on a group, in the request's transaction: complete the kept copy (one kept copy,
	`merge`), move the others to the trash, stack the kept ones (`stack`), and remember that the kept items
	are not duplicates of each other. Returns an undo token valid for 15 minutes."""
	from cloudy_lens import geo, lens, stacks

	g = _group(user, group_id, lock=True)
	if g.state not in ("open", "skipped"):
		raise ApiError(409, "group_changed", "This group was already reviewed")
	rows = frappe.db.sql(
		f"""select {lens.ASSET_FIELDS}, dup_group, source from `tabLens Asset`
		where owner_user = %s and dup_group = %s and trashed = 0 and hidden = 0 and locked = 0 for update""",
		(user, g.name),
		as_dict=True,
	)
	by_id = {r.name: r for r in rows}
	_check_split(by_id, keep, trash)
	if not keep and not trash_all:
		raise ApiError(409, "keeps_nothing", "Keep at least one item, or confirm that all go to the trash")
	if stack and len(keep) < 2:
		raise _invalid("stack", "stacking needs at least two kept items")
	undo: dict = {
		"user": user,
		"group": {"name": g.name, "state": g.state},
		"members": list(by_id),
		"trashed": [],
		"favorite": [],
		"albums_added": [],
		"album_covers": [],
		"geo": [],
		"faces": [],
		"dismissed": [],
		"stack": None,
		"stack_before": {r.name: r.stack for r in rows},
	}
	merged: dict = {}
	if merge and len(keep) == 1 and trash:
		keeper = by_id[keep[0]]
		plan = _merge_plan(user, keeper, [by_id[x] for x in trash], location_from)
		added = []
		for a in plan["albums"]:
			if a["allowed"]:
				lens._add_to_album(a["id"], user, [keeper.name])
				added.append(a["id"])
		undo["albums_added"] = [[a, keeper.name] for a in added]
		for album in plan["album_covers"]:
			undo["album_covers"].append([album, frappe.db.get_value("Lens Album", album, "cover_asset")])
			frappe.db.set_value("Lens Album", album, "cover_asset", keeper.name, update_modified=False)
		if plan["favorite"]:
			lens.apply(user, [keeper.name], "favorite")
			undo["favorite"].append(keeper.name)
		if plan["location"]:
			undo["geo"].append(
				{
					"name": keeper.name,
					**{
						k: keeper.get(k)
						for k in (
							"geo_mode",
							"geo_latitude",
							"geo_longitude",
							"geo_place_name",
							"geo_place_region",
							"geo_place_country",
						)
					},
				}
			)
			loc = plan["location"]
			geo.set_location(
				user,
				[keeper.name],
				{"mode": "set", "latitude": loc["latitude"], "longitude": loc["longitude"]},
			)
		for p in plan["people"]:
			face = frappe.db.get_value(
				"Lens Face", p["face"], ["name", "person", "locked", "source"], as_dict=True
			)
			undo["faces"].append(dict(face))
			frappe.db.sql(
				"update `tabLens Face` set person = %s, source = 'user' where name = %s and owner_user = %s",
				(p["person"], p["face"], user),
			)
		merged = {
			"albums": len(added),
			"favorite": plan["favorite"],
			"location": bool(plan["location"]),
			"people": len(plan["people"]),
			"conflicts": plan["conflicts"],
		}
	if trash:
		lens.apply(user, trash, "trash")  # Live Photo motion parts go along
		undo["trashed"] = trash
	# The kept items are not duplicates of each other: their pairs are set aside for good.
	if len(keep) > 1:
		kept = tuple(keep)
		undo["dismissed"] = [
			list(p)
			for p in frappe.db.sql(
				f"select a, b from `{PAIRS}` where a in %s and b in %s and dismissed = 0", (kept, kept)
			)
		]
		frappe.db.sql(f"update `{PAIRS}` set dismissed = 1 where a in %s and b in %s", (kept, kept))
	if stack:
		undo["stack"] = stacks.create(user, keep, cover=keep[0])["id"]
	frappe.db.sql("update `tabLens Asset` set dup_group = null where dup_group = %s", g.name)
	frappe.db.set_value(
		"Lens Duplicate Group",
		g.name,
		{
			"state": outcome,
			"reviewed_at": now_datetime(),
			"outcome": json.dumps({"kept": len(keep), "trashed": len(trash), "stacked": bool(stack)}),
		},
		update_modified=False,
	)
	if merged.get("people"):
		from cloudy_lens import faces

		faces._cleanup_people(user)
		faces.update_covers(user)
	schedule(user)
	token = uuid.uuid4().hex
	frappe.cache.set_value(_undo_key(token), undo, expires_in_sec=UNDO_SECONDS)
	return {"undo": token, "kept": len(keep), "trashed": len(trash), "stacked": bool(stack), "merged": merged}


def set_state(user: str, group_id: str, state: str) -> dict:
	"""Skip (review later) or reopen a group; "not duplicates" sets its pairs aside for good (undoable)."""
	g = _group(user, group_id, lock=True)
	if state in ("skipped", "open"):
		if g.state not in ("open", "skipped"):
			raise ApiError(409, "group_changed", "This group was already reviewed")
		frappe.db.set_value("Lens Duplicate Group", g.name, "state", state, update_modified=False)
		return {"state": state}
	ids = [
		r[0]
		for r in frappe.db.sql(
			"select name from `tabLens Asset` where dup_group = %s and owner_user = %s and trashed = 0",
			(g.name, user),
		)
	]
	return resolve(user, group_id, ids, [], merge=False, outcome="dismissed")


def undo(user: str, token: str) -> dict:
	"""Reverse one resolution within 15 minutes, once: items come back from the trash, merged metadata
	and album memberships are taken back, the stack it made is undone and the group is open again."""
	import re

	from cloudy_lens import lens, stacks

	key = _undo_key(token)
	data = frappe.cache.get_value(key) if re.fullmatch(r"[0-9a-f]{32}", token or "") else None
	if not data or data.get("user") != user:
		raise ApiError(404, "not_found", "Nothing to undo")
	frappe.cache.delete_value(key)
	present = set(
		frappe.get_all(
			"Lens Asset", filters={"name": ["in", data["members"] or [""]], "owner_user": user}, pluck="name"
		)
	)
	restore = [x for x in data["trashed"] if x in present]
	if restore:
		lens.apply(user, restore, "restore")
	for x in data["favorite"]:
		if x in present:
			lens.apply(user, [x], "unfavorite")
	for album, asset in data["albums_added"]:
		frappe.db.delete("Lens Album Item", {"album": album, "asset": asset})
	for album, cover in data["album_covers"]:
		if frappe.db.exists("Lens Album", album):
			frappe.db.set_value("Lens Album", album, "cover_asset", cover, update_modified=False)
	for gv in data["geo"]:
		if gv["name"] in present:
			frappe.db.set_value("Lens Asset", gv["name"], {k: v for k, v in gv.items() if k != "name"})
	for f in data["faces"]:
		frappe.db.sql(
			"update `tabLens Face` set person = %s, locked = %s, source = %s where name = %s and owner_user = %s",
			(f["person"], cint(f["locked"]), f["source"], f["name"], user),
		)
	for a, b in data["dismissed"]:
		frappe.db.sql(f"update `{PAIRS}` set dismissed = 0 where a = %s and b = %s", (a, b))
	if data["stack"] and frappe.db.exists("Lens Stack", data["stack"]):
		stacks.unstack(user, data["stack"])
		for x, sid in data["stack_before"].items():
			if sid and x in present and frappe.db.exists("Lens Stack", sid):
				frappe.db.set_value("Lens Asset", x, "stack", sid, update_modified=False)
				stacks.normalize(sid)
	gid = data["group"]["name"]
	if frappe.db.exists("Lens Duplicate Group", gid):
		frappe.db.set_value(
			"Lens Duplicate Group",
			gid,
			{"state": data["group"]["state"], "reviewed_at": None, "outcome": None},
			update_modified=False,
		)
		ids = tuple(x for x in data["members"] if x in present)
		if ids:
			frappe.db.sql("update `tabLens Asset` set dup_group = %s where name in %s", (gid, ids))
	if data["faces"]:
		from cloudy_lens import faces

		faces._cleanup_people(user)
		faces.update_covers(user)
	schedule(user)
	return {"restored": len(restore), "group": gid}


def resolve_many(user: str, group_ids: list[str], mode: str) -> dict:
	"""Bulk review: apply the recommendation (keep the recommended copy, merge, trash the others), keep
	everything, or mark the groups as not duplicates. One undo token covers the whole batch."""
	tokens, kept, trashed, failed = [], 0, 0, []
	for gid in dict.fromkeys(group_ids):
		try:
			if mode == "dismiss":
				r = set_state(user, gid, "dismissed")
			else:
				d = detail(user, gid)
				ids = [i["id"] for i in d["items"]]
				keep = ids if mode == "keep_all" or d["level"] == "similar" else d["recommended"]
				r = resolve(user, gid, keep, [x for x in ids if x not in keep], merge=True)
		except ApiError as e:
			failed.append({"id": gid, "error": e.code})
			continue
		tokens.append(r["undo"])
		kept += r["kept"]
		trashed += r["trashed"]
	token = None
	if tokens:
		token = uuid.uuid4().hex
		frappe.cache.set_value(_undo_key(token), {"user": user, "batch": tokens}, expires_in_sec=UNDO_SECONDS)
	return {"resolved": len(tokens), "kept": kept, "trashed": trashed, "failed": failed, "undo": token}


def undo_any(user: str, token: str) -> dict:
	"""Undo one resolution or a whole batch."""
	import re

	key = _undo_key(token)
	data = frappe.cache.get_value(key) if re.fullmatch(r"[0-9a-f]{32}", token or "") else None
	if data and data.get("user") == user and "batch" in data:
		frappe.cache.delete_value(key)
		restored = 0
		for t in reversed(data["batch"]):
			try:
				restored += undo(user, t)["restored"]
			except ApiError:
				pass
		return {"restored": restored, "group": None}
	return undo(user, token)


# --- administration ---------------------------------------------------------------------------------------


def admin_overview() -> dict:
	counts = {
		f"{r[0]}:{r[1]}": cint(r[2])
		for r in frappe.db.sql(
			"select level, state, count(*) from `tabLens Duplicate Group` group by level, state"
		)
	}
	pairs = dict(frappe.db.sql(f"select level, count(*) from `{PAIRS}` where dismissed = 0 group by level"))
	states = dict(
		frappe.db.sql(
			"select coalesce(dup_state, ''), count(*) from `tabLens Asset` where hidden = 0 and trashed = 0 group by dup_state"
		)
	)
	return {
		"settings": settings(),
		"groups": counts,
		"pairs": {k: cint(v) for k, v in pairs.items()},
		"pending": cint(states.get("pending")),
		"examined": cint(states.get("done")),
		"dismissed": cint(frappe.db.sql(f"select count(*) from `{PAIRS}` where dismissed = 1")[0][0]),
	}


def admin_action(action: str) -> dict:
	if action == "detect":
		return {"queued": queue()}
	raise _invalid("action", "unknown action")
