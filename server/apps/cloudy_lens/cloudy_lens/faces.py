"""People: face detection results, recognition (clustering) and their management.

The cloudy-faces worker (tools/faces) runs Immich's face models (InsightFace buffalo_l: RetinaFace/SCRFD
detection, ArcFace-R50 embeddings, ONNX Runtime on the CPU) on each asset's upright preview, writes a small
thumbnail per face to the asset's derived directory and reports boxes and 512-dimension embeddings here.
Nothing leaves the server; embeddings are never returned to clients.

Recognition follows Immich's incremental algorithm (person.service `handleRecognizeFaces`): for each face
without a person, its nearest faces in the same library within `max_distance` (cosine) are looked up; it
joins the person of the nearest match that has one; a face with at least `min_faces` close matches (a
"core" face) starts a new person; other faces wait and are retried once all core faces are placed. Faces a
user assigned or removed are never changed automatically. Libraries are processed separately: embeddings
and people of one account are never compared with another's.
"""

from __future__ import annotations

import base64
import json
import re
import time
import uuid

import frappe
from cloudy_core.api.router import ApiError
from cloudy_core.storage import media
from frappe.utils import add_to_date, cint, flt, now_datetime

MODEL = "buffalo_l"
DIM = 512
MAX_ATTEMPTS = 3
LEASE_MINUTES = 10
SETTINGS_KEY = "cloudy_lens_faces"
WORKER_KEY = "cloudy:faces:worker"
DEFAULTS = {
	"enabled": True,
	"paused": False,
	# Immich's defaults (machineLearning.facialRecognition).
	"min_score": 0.7,
	"max_distance": 0.5,
	"min_faces": 3,
	# Persons whose average faces are this close are offered for merging.
	"duplicate_distance": 0.38,
	# Worker: assets per claim, ONNX Runtime threads, seconds without work before models are unloaded.
	"batch": 4,
	"threads": 2,
	"idle_unload": 300,
}
LIMITS = {
	"min_score": (0.3, 0.99),
	"max_distance": (0.1, 1.0),
	"min_faces": (1, 20),
	"duplicate_distance": (0.1, 0.8),
	"batch": (1, 16),
	"threads": (1, 4),
	"idle_unload": (30, 3600),
}
THUMB_RE = re.compile(r"[0-9a-f]{16}")
# Faces of these assets are looked for: processed, listed (not a Live Photo's motion part), with a preview.
ELIGIBLE = """a.hidden = 0 and a.trashed = 0 and a.media_state = 'ready'
	and exists (select 1 from `tabCloudy Media Item` m where m.name = a.`blob` and find_in_set('preview', m.variants))"""


# --- settings ---------------------------------------------------------------------------------------------


def settings() -> dict:
	raw = frappe.db.get_global(SETTINGS_KEY)
	stored = json.loads(raw) if raw else {}
	return {**DEFAULTS, **{k: v for k, v in stored.items() if k in DEFAULTS}}


def save_settings(changes: dict) -> dict:
	current = settings()
	for key, value in changes.items():
		if key not in DEFAULTS:
			continue
		if isinstance(DEFAULTS[key], bool):
			current[key] = bool(value)
		else:
			low, high = LIMITS[key]
			value = float(value) if isinstance(DEFAULTS[key], float) else int(value)
			if not low <= value <= high:
				raise ApiError(
					400,
					"validation_error",
					"Invalid request",
					errors=[{"field": key, "message": f"between {low} and {high}"}],
				)
			current[key] = value
	frappe.db.set_global(SETTINGS_KEY, json.dumps(current))
	return current


# --- queueing ---------------------------------------------------------------------------------------------


def on_asset_ready(asset_id: str) -> None:
	"""An asset's derivatives were (re)made: look for faces again (results are reconciled, so names stay)."""
	if settings()["enabled"]:
		frappe.db.sql(
			f"""update `tabLens Asset` a set a.faces_state = 'pending', a.faces_attempts = 0, a.faces_error = null
			where a.name = %s and {ELIGIBLE}""",
			asset_id,
		)


def queue(user: str | None = None, ids: list[str] | None = None, missing_only: bool = True) -> int:
	"""Queue assets for detection: the ones never scanned (or all of them, or the ids given)."""
	where = [ELIGIBLE]
	params: dict = {}
	if user:
		where.append("a.owner_user = %(user)s")
		params["user"] = user
	if ids:
		where.append("a.name in %(ids)s")
		params["ids"] = tuple(ids)
	if missing_only:
		where.append("(a.faces_state is null or a.faces_state = '')")
	else:
		where.append("(a.faces_state is null or a.faces_state <> 'processing')")
	cond = " and ".join(where)
	count = cint(frappe.db.sql(f"select count(*) from `tabLens Asset` a where {cond}", params)[0][0])
	frappe.db.sql(
		f"""update `tabLens Asset` a set a.faces_state = 'pending', a.faces_attempts = 0, a.faces_error = null
		where {cond}""",
		params,
	)
	return count


def retry_failed() -> int:
	count = cint(frappe.db.count("Lens Asset", {"faces_state": "failed"}))
	frappe.db.sql(
		"""update `tabLens Asset` set faces_state = 'pending', faces_attempts = 0, faces_error = null
		where faces_state = 'failed'"""
	)
	return count


# --- worker protocol --------------------------------------------------------------------------------------


def _config(s: dict) -> dict:
	return {k: s[k] for k in ("min_score", "threads", "idle_unload", "batch")} | {"model": MODEL}


def claim(b: dict) -> dict:
	"""Lease up to `batch` assets, most recently taken first (what people look at first)."""
	from cloudy_core.storage import workers

	s = settings()
	stats = b.get("stats") or {}
	frappe.cache.set_value(WORKER_KEY, {**stats, "seen_at": time.time()}, expires_in_sec=600)
	allowed = workers.check_in(
		"faces", b.get("worker", ""), b.get("contract"), b.get("tasks"), stats.get("version", "")
	)
	if "faces" not in allowed:  # an outdated worker image: no work until it is rebuilt
		return {"jobs": [], "paused": True, "outdated": True, "config": _config(s)}
	if not s["enabled"] or s["paused"]:
		return {"jobs": [], "paused": True, "config": _config(s)}
	if "crop" in allowed:
		crops = _crop_jobs()  # someone just drew these faces: before the backlog
		if crops:
			return {"jobs": crops, "paused": False, "config": _config(s)}
	now = now_datetime()
	rows = frappe.db.sql(
		"""select a.name, a.owner_user, m.object_key, a.kind from `tabLens Asset` a
		join `tabCloudy Media Item` m on m.name = a.`blob`
		where a.faces_attempts < %(max)s and a.hidden = 0 and a.trashed = 0 and find_in_set('preview', m.variants)
			and (a.faces_state = 'pending' or (a.faces_state = 'processing' and a.faces_leased_until < %(now)s))
		order by a.taken_at desc limit %(limit)s for update skip locked""",
		{"max": MAX_ATTEMPTS, "now": now, "limit": cint(s["batch"])},
		as_dict=True,
	)
	leased = add_to_date(now, minutes=LEASE_MINUTES)
	for r in rows:
		frappe.db.sql(
			"""update `tabLens Asset` set faces_state = 'processing', faces_leased_until = %s,
			faces_attempts = faces_attempts + 1 where name = %s""",
			(leased, r.name),
		)
	return {
		"jobs": [
			{"asset": r.name, "key": r.object_key, "kind": r.kind, "task": "faces", "contract": 1}
			for r in rows
		],
		"paused": False,
		"config": _config(s),
	}


def _iou(a: tuple, b: tuple) -> float:
	w = max(0.0, min(a[2], b[2]) - max(a[0], b[0]))
	h = max(0.0, min(a[3], b[3]) - max(a[1], b[1]))
	inter = w * h
	union = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter
	return inter / union if union > 0 else 0.0


def _valid_embedding(value: str) -> bool:
	try:
		raw = base64.b64decode(value, validate=True)
	except ValueError:
		return False
	return len(raw) == DIM * 4


def report(b: dict) -> dict:
	"""Detection result of one asset. New faces are matched to the asset's earlier faces by box overlap,
	so a re-scan keeps names and manual corrections; faces no longer found are removed."""
	asset_id = b["asset"]
	row = frappe.db.sql(
		"select name, owner_user, faces_state, faces_attempts from `tabLens Asset` where name = %s for update",
		asset_id,
		as_dict=True,
	)
	if not row or row[0].faces_state != "processing":
		return {"accepted": False}  # lease lost or the asset is gone: ignore the late result
	a = row[0]
	if b.get("error"):
		final = bool(b.get("permanent")) or cint(a.faces_attempts) >= MAX_ATTEMPTS
		frappe.db.set_value(
			"Lens Asset",
			asset_id,
			{
				"faces_state": "failed" if final else "pending",
				"faces_leased_until": None,
				"faces_error": str(b["error"])[:300],
			},
			update_modified=False,
		)
		return {"accepted": True}
	found = []
	for f in b.get("faces") or []:
		box = tuple(min(1.0, max(0.0, flt(v))) for v in f["box"])
		if box[2] <= box[0] or box[3] <= box[1] or not _valid_embedding(f["embedding"]):
			continue
		thumb = f.get("thumb") or ""
		found.append({"box": box, "score": flt(f["score"]), "embedding": f["embedding"], "thumb": thumb})
	old = frappe.db.sql(
		"""select name, person, locked, source, thumb, x1, y1, x2, y2 from `tabLens Face`
		where asset = %s and ifnull(model, '') <> 'manual'""",
		asset_id,
		as_dict=True,
	)
	# Faces drawn by the user are not detections: a scan neither matches nor removes them, and their
	# thumbnails stay (the worker prunes everything not listed in `keep`).
	manual_thumbs = [
		r[0]
		for r in frappe.db.sql(
			"select thumb from `tabLens Face` where asset = %s and model = 'manual' and thumb <> ''", asset_id
		)
	]
	kept = set()
	for f in sorted(found, key=lambda f: -f["score"]):
		best, best_iou = None, 0.5
		for o in old:
			if o.name in kept:
				continue
			iou = _iou(f["box"], (o.x1, o.y1, o.x2, o.y2))
			if iou > best_iou:
				best, best_iou = o, iou
		values = {
			"x1": f["box"][0],
			"y1": f["box"][1],
			"x2": f["box"][2],
			"y2": f["box"][3],
			"score": f["score"],
			"embedding": f["embedding"],
			"model": MODEL,
			"thumb": f["thumb"] if THUMB_RE.fullmatch(f["thumb"]) else "",
		}
		if best:
			kept.add(best.name)
			frappe.db.set_value("Lens Face", best.name, values, update_modified=False)
		else:
			frappe.get_doc(
				{
					"doctype": "Lens Face",
					"owner_user": a.owner_user,
					"asset": asset_id,
					"source": "auto",
					**values,
				}
			).db_insert()
	gone = [o.name for o in old if o.name not in kept]
	if gone:
		frappe.db.delete("Lens Face", {"name": ["in", gone]})
	frappe.db.set_value(
		"Lens Asset",
		asset_id,
		{"faces_state": "done", "faces_leased_until": None, "faces_error": None, "faces_at": now_datetime()},
		update_modified=False,
	)
	if gone:
		_cleanup_people(a.owner_user)
	if found:
		schedule_recognition(a.owner_user)
	return {"accepted": True, "keep": manual_thumbs}


# --- recognition ------------------------------------------------------------------------------------------


def schedule_recognition(user: str) -> None:
	frappe.enqueue(
		"cloudy_lens.faces.recognize",
		queue="long",
		job_id=f"cloudy-faces-{user}",
		deduplicate=True,
		enqueue_after_commit=True,
		user=user,
	)


def _matrix(rows: list):
	import numpy as np

	m = np.frombuffer(b"".join(base64.b64decode(r.embedding) for r in rows), dtype=np.float32)
	m = m.reshape(len(rows), DIM).copy()
	m /= np.maximum(np.linalg.norm(m, axis=1, keepdims=True), 1e-12)
	return m


def recognize(user: str) -> dict:
	"""Place this library's unassigned faces (background job, see the module docstring). One run per
	library at a time; a run asked for meanwhile happens right after."""
	key = frappe.cache.make_key(f"cloudy:faces:recognizing:{user}")
	again = frappe.cache.make_key(f"cloudy:faces:recognize-again:{user}")
	if not frappe.cache.set(key, 1, nx=True, ex=600):
		frappe.cache.set(again, 1, ex=600)
		return {"skipped": True}
	try:
		while True:
			frappe.cache.delete(again)
			result = _recognize(user)
			if not frappe.cache.get(again):
				return result
	finally:
		frappe.cache.delete(key)


def _recognize(user: str) -> dict:
	import numpy as np

	s = settings()
	max_d, min_faces = flt(s["max_distance"]), cint(s["min_faces"])
	rows = frappe.db.sql(
		"""select f.name, f.person, f.locked, f.embedding, f.score, a.archived from `tabLens Face` f
		join `tabLens Asset` a on a.name = f.asset
		where f.owner_user = %s and a.trashed = 0 and f.embedding is not null and f.embedding <> ''
			and f.rejected = 0
		order by f.creation, f.name""",
		user,
		as_dict=True,
	)
	if not rows:
		return {"assigned": 0, "created": 0}
	started = time.monotonic()
	emb = _matrix(rows)
	person = [r.person or None for r in rows]
	todo = [i for i, r in enumerate(rows) if not r.person and not r.locked]
	assigned, created = {}, []
	chunk = 512
	for deferred in (False, True):
		later = []
		for start in range(0, len(todo), chunk):
			part = todo[start : start + chunk]
			dist = 1.0 - emb[part] @ emb.T  # (part, all) cosine distances
			for k, i in enumerate(part):
				if person[i]:
					continue
				d = dist[k]
				close = np.flatnonzero(d <= max_d)
				close = close[np.argsort(d[close], kind="stable")]
				matches = close[:min_faces]
				if min_faces > 1 and len(matches) <= 1:
					continue  # alone so far: waits for similar faces
				pid = next((person[j] for j in matches if person[j]), None)
				if not pid:  # the nearest face with a person, within the distance
					pid = next((person[j] for j in close if person[j]), None)
				core = len(matches) >= min_faces and not rows[i].archived
				if not core and not deferred:
					later.append(i)
					continue
				if not pid and core:
					pid = str(uuid.uuid4())
					created.append((pid, rows[i].name))
				if pid:
					person[i] = pid
					assigned[rows[i].name] = pid
		todo = later
	for pid, face in created:
		frappe.get_doc(
			{"doctype": "Lens Person", "name": pid, "owner_user": user, "cover_face": face}
		).db_insert()
	changed = 0
	for face, pid in assigned.items():
		# Only faces still unassigned and not held by the user (they may have edited meanwhile).
		frappe.db.sql(
			"update `tabLens Face` set person = %s where name = %s and person is null and locked = 0",
			(pid, face),
		)
		changed += 1
	_cleanup_people(user)
	update_covers(user)
	frappe.db.commit()
	result = {
		"assigned": changed,
		"created": len(created),
		"faces": len(rows),
		"ms": round((time.monotonic() - started) * 1000),
	}
	frappe.cache.set_value(
		f"cloudy:faces:recognized:{user}", {**result, "at": time.time()}, expires_in_sec=86400
	)
	return result


def _cleanup_people(user: str) -> None:
	"""People without faces are removed (merged away, every face corrected or the photos deleted)."""
	frappe.db.sql(
		"""delete p from `tabLens Person` p where p.owner_user = %s
		and not exists (select 1 from `tabLens Face` f where f.person = p.name)""",
		user,
	)


def update_covers(user: str, person: str | None = None) -> None:
	"""Each person's representative face: the user's choice, else their sharpest, largest frontal face."""
	cond, params = (
		("and p.name = %(person)s", {"user": user, "person": person}) if person else ("", {"user": user})
	)
	people = frappe.db.sql(
		f"""select p.name, p.cover_face, p.cover_locked from `tabLens Person` p
		where p.owner_user = %(user)s {cond}""",
		params,
		as_dict=True,
	)
	for p in people:
		current = (
			frappe.db.get_value("Lens Face", p.cover_face, ["person", "thumb"], as_dict=True)
			if p.cover_face
			else None
		)
		if p.cover_locked and current and current.person == p.name and current.thumb:
			continue
		best = frappe.db.sql(
			"""select f.name from `tabLens Face` f join `tabLens Asset` a on a.name = f.asset
			where f.person = %s and a.trashed = 0 and a.hidden = 0 and a.locked = 0 and f.thumb <> ''
			order by f.score * (f.x2 - f.x1) * (f.y2 - f.y1) desc limit 1""",
			p.name,
		)
		face = best[0][0] if best else None
		if face and face != p.cover_face:
			frappe.db.set_value(
				"Lens Person", p.name, {"cover_face": face, "cover_locked": 0}, update_modified=False
			)


# --- people (user) ----------------------------------------------------------------------------------------


def _person(user: str, person_id: str, lock: bool = False):
	rows = frappe.db.sql(
		"select * from `tabLens Person` where name = %s and owner_user = %s"
		+ (" for update" if lock else ""),
		(person_id, user),
		as_dict=True,
	)
	if not rows:
		raise ApiError(404, "not_found", "Not found")
	return rows[0]


def _face_links(user: str, faces: list) -> dict[str, str]:
	"""Thumbnail links of faces (derived variant face:<id> of their asset's object)."""
	if not faces:
		return {}
	rows = frappe.db.sql(
		"""select f.name, f.thumb, a.ref, m.object_key from `tabLens Face` f
		join `tabLens Asset` a on a.name = f.asset join `tabCloudy Media Item` m on m.name = a.`blob`
		where f.name in %s and f.thumb <> ''""",
		(tuple(faces),),
		as_dict=True,
	)
	scope = media.link_scope() if rows else None
	return {r.name: media.derived_link(user, r.ref, r.object_key, "face:" + r.thumb, scope) for r in rows}


def _counts(user: str) -> dict[str, tuple[int, int]]:
	rows = frappe.db.sql(
		"""select f.person, count(*), count(distinct f.asset) from `tabLens Face` f
		join `tabLens Asset` a on a.name = f.asset
		where f.owner_user = %s and f.person is not null and a.trashed = 0 and a.hidden = 0 and a.locked = 0
		group by f.person""",
		user,
	)
	return {r[0]: (cint(r[1]), cint(r[2])) for r in rows}


def _view(p, counts: dict, links: dict) -> dict:
	faces, assets = counts.get(p.name, (0, 0))
	return {
		"id": p.name,
		"name": p.label or "",
		"hidden": bool(p.hidden),
		"favorite": bool(p.favorite),
		"birth_date": str(p.birth_date) if p.birth_date else None,
		"faces": faces,
		"assets": assets,
		"thumb": links.get(p.cover_face),
		"updated_at": p.modified,
	}


def people(user: str, include_hidden: bool = True, brief: bool = False) -> dict:
	"""Everyone recognised in the library: favourites, then named people, then by number of photos.
	`brief` leaves out the unrecognised faces and the library's progress (Explore and filters)."""
	rows = frappe.db.sql(
		"select * from `tabLens Person` where owner_user = %s"
		+ ("" if include_hidden else " and hidden = 0"),
		user,
		as_dict=True,
	)
	counts = _counts(user)
	links = _face_links(user, [r.cover_face for r in rows if r.cover_face])
	out = [_view(r, counts, links) for r in rows if counts.get(r.name)]
	out.sort(key=lambda p: (not p["favorite"], not p["name"], -p["assets"], p["name"].lower()))
	if brief:
		return {"people": out}
	unassigned = cint(
		frappe.db.sql(
			"""select count(*) from `tabLens Face` f join `tabLens Asset` a on a.name = f.asset
			where f.owner_user = %s and f.person is null and f.rejected = 0 and a.trashed = 0 and a.hidden = 0 and a.locked = 0""",
			user,
		)[0][0]
	)
	return {"people": out, "unassigned_faces": unassigned, "status": library_status(user)}


def person(user: str, person_id: str) -> dict:
	p = _person(user, person_id)
	return _view(p, _counts(user), _face_links(user, [p.cover_face] if p.cover_face else []))


def library_status(user: str) -> dict:
	rows = dict(
		frappe.db.sql(
			f"""select coalesce(nullif(a.faces_state, ''), 'new'), count(*) from `tabLens Asset` a
			where a.owner_user = %s and {ELIGIBLE} group by 1""",
			user,
		)
	)
	s = settings()
	return {
		"enabled": bool(s["enabled"]),
		"paused": bool(s["paused"]),
		"done": cint(rows.get("done")),
		"pending": cint(rows.get("pending")) + cint(rows.get("processing")) + cint(rows.get("new")),
		"failed": cint(rows.get("failed")),
	}


def clean_name(value: str | None) -> str:
	value = "".join(c for c in (value or "") if c >= " " and c != "\x7f").strip()
	return re.sub(r"\s+", " ", value)[:120]


def update_person(user: str, person_id: str, b: dict) -> dict:
	p = _person(user, person_id, lock=True)
	values = {}
	if "name" in b:
		values["label"] = clean_name(b["name"]) or None
	if "hidden" in b:
		values["hidden"] = int(bool(b["hidden"]))
	if "favorite" in b:
		values["favorite"] = int(bool(b["favorite"]))
	if "birth_date" in b:
		values["birth_date"] = b["birth_date"] or None
	if b.get("cover_face"):
		face = frappe.db.get_value("Lens Face", b["cover_face"], ["person", "thumb"], as_dict=True)
		if not face or face.person != p.name or not face.thumb:
			raise ApiError(
				400,
				"validation_error",
				"Invalid request",
				errors=[{"field": "cover_face", "message": "not this person's face"}],
			)
		values.update(cover_face=b["cover_face"], cover_locked=1)
	if values:
		frappe.db.set_value("Lens Person", p.name, values)
	return person(user, person_id)


def merge(user: str, target_id: str, source_ids: list[str]) -> dict:
	"""Move every face of the sources to the target and remove the sources (Immich's merge)."""
	target = _person(user, target_id, lock=True)
	sources = [s for s in dict.fromkeys(source_ids) if s != target.name]
	for sid in sources:
		src = _person(user, sid, lock=True)
		frappe.db.sql("update `tabLens Face` set person = %s where person = %s", (target.name, src.name))
		if not target.label and src.label:
			frappe.db.set_value("Lens Person", target.name, "label", src.label)
			target.label = src.label
		frappe.db.delete("Lens Person", src.name)
	not_same = set(json.loads(target.not_same or "[]")) - set(sources)
	frappe.db.set_value("Lens Person", target.name, "not_same", json.dumps(sorted(not_same)))
	update_covers(user, target.name)
	return person(user, target.name)


def not_same(user: str, person_id: str, other_id: str) -> None:
	"""Dismiss a merge suggestion (stored on both people)."""
	a, b = _person(user, person_id, lock=True), _person(user, other_id, lock=True)
	for p, o in ((a, b), (b, a)):
		values = set(json.loads(p.not_same or "[]")) | {o.name}
		frappe.db.set_value(
			"Lens Person", p.name, "not_same", json.dumps(sorted(values)), update_modified=False
		)


def suggestions(user: str, limit: int = 30) -> list[dict]:
	"""Pairs of people who are probably the same (average faces within `duplicate_distance`)."""
	import numpy as np

	rows = frappe.db.sql(
		"""select f.person, f.embedding from `tabLens Face` f join `tabLens Person` p on p.name = f.person
		join `tabLens Asset` a on a.name = f.asset
		where f.owner_user = %s and a.trashed = 0 and p.hidden = 0 and f.embedding is not null and f.embedding <> ''""",
		user,
		as_dict=True,
	)
	if len(rows) < 2:
		return []
	emb = _matrix(rows)
	ids = sorted({r.person for r in rows})
	index = {p: i for i, p in enumerate(ids)}
	cent = np.zeros((len(ids), DIM), dtype=np.float32)
	np.add.at(cent, [index[r.person] for r in rows], emb)
	cent /= np.maximum(np.linalg.norm(cent, axis=1, keepdims=True), 1e-12)
	dist = 1.0 - cent @ cent.T
	limit_d = flt(settings()["duplicate_distance"])
	meta = {
		r.name: r
		for r in frappe.db.sql(
			"select name, not_same from `tabLens Person` where owner_user = %s", user, as_dict=True
		)
	}
	pairs = []
	for i, j in zip(*np.nonzero(np.triu(dist <= limit_d, k=1)), strict=True):
		a, b = ids[i], ids[j]
		if b in json.loads((meta.get(a) or {}).get("not_same") or "[]"):
			continue
		pairs.append((float(dist[i, j]), a, b))
	pairs.sort()
	pairs = pairs[:limit]
	wanted = {p for _, a, b in pairs for p in (a, b)}
	views = {p["id"]: p for p in people(user)["people"] if p["id"] in wanted}
	return [
		{"distance": round(d, 3), "a": views[a], "b": views[b]}
		for d, a, b in pairs
		if a in views and b in views
	]


def person_faces(user: str, person_id: str | None, limit: int = 300, offset: int = 0) -> dict:
	"""Faces of a person (or the unassigned ones, person_id None), for review and correction."""
	if person_id:
		_person(user, person_id)
	rows = frappe.db.sql(
		f"""select f.name, f.asset, f.person, f.score, f.locked, f.source, a.taken_at from `tabLens Face` f
		join `tabLens Asset` a on a.name = f.asset
		where f.owner_user = %(user)s and a.trashed = 0 and a.hidden = 0 and a.locked = 0
			and {"f.person = %(person)s" if person_id else "f.person is null and f.rejected = 0"}
		order by a.taken_at desc, f.name limit %(limit)s offset %(offset)s""",
		{"user": user, "person": person_id, "limit": cint(limit) + 1, "offset": cint(offset)},
		as_dict=True,
	)
	more = len(rows) > limit
	rows = rows[:limit]
	links = _face_links(user, [r.name for r in rows])
	return {
		"faces": [
			{
				"id": r.name,
				"asset": r.asset,
				"person": r.person,
				"score": round(flt(r.score), 3),
				"manual": r.source == "user" or bool(r.locked),
				"thumb": links.get(r.name),
				"taken_at": r.taken_at,
			}
			for r in rows
		],
		"more": more,
	}


def asset_faces(user: str, asset_id: str) -> list[dict]:
	"""The faces in one of the user's photos with their people (the details panel)."""
	rows = frappe.db.sql(
		"""select f.name, f.person, f.x1, f.y1, f.x2, f.y2, f.score, f.source, f.locked, p.label, p.hidden
		from `tabLens Face` f left join `tabLens Person` p on p.name = f.person
		where f.asset = %s and f.owner_user = %s and f.rejected = 0 order by f.x1""",
		(asset_id, user),
		as_dict=True,
	)
	links = _face_links(user, [r.name for r in rows])
	return [
		{
			"id": r.name,
			"box": [round(flt(r.x1), 4), round(flt(r.y1), 4), round(flt(r.x2), 4), round(flt(r.y2), 4)],
			"person": {"id": r.person, "name": r.label or "", "hidden": bool(r.hidden)} if r.person else None,
			"manual": r.source == "user" or bool(r.locked),
			"thumb": links.get(r.name),
		}
		for r in rows
	]


def assign(user: str, face_ids: list[str], person_id: str | None, new_name: str | None = None) -> dict:
	"""Move faces to a person (an existing one, a new one with a name), or take them off any person
	(person_id None and no name). Either way the faces are the user's decision from now on."""
	faces = frappe.db.sql(
		"select name, person from `tabLens Face` where name in %s and owner_user = %s for update",
		(tuple(face_ids), user),
		as_dict=True,
	)
	if len(faces) != len(set(face_ids)):
		raise ApiError(404, "not_found", "Not found")
	undo = _snapshot(
		user,
		[f.name for f in faces],
		[f.person for f in faces if f.person] + ([person_id] if person_id else []),
	)
	target = None
	if person_id:
		target = _person(user, person_id, lock=True).name
	elif new_name is not None:
		name = clean_name(new_name)
		if not name:
			raise ApiError(
				400, "validation_error", "Invalid request", errors=[{"field": "name", "message": "required"}]
			)
		target = str(uuid.uuid4())
		frappe.get_doc(
			{
				"doctype": "Lens Person",
				"name": target,
				"owner_user": user,
				"label": name,
				"cover_face": faces[0].name,
			}
		).db_insert()
		undo["created_persons"].append(target)
	affected = {f.person for f in faces if f.person} | ({target} if target else set())
	frappe.db.sql(
		"""update `tabLens Face` set person = %s, source = 'user', locked = %s where name in %s""",
		(target, 0 if target else 1, tuple(face_ids)),
	)
	_cleanup_people(user)
	for p in affected:
		if frappe.db.exists("Lens Person", p):
			update_covers(user, p)
	return {"person": person(user, target) if target else None, "changed": len(faces), "undo": _keep(undo)}


# --- manual faces and undo --------------------------------------------------------------------------------

UNDO_SECONDS = 15 * 60
PERSON_FIELDS = (
	"name",
	"owner_user",
	"label",
	"cover_face",
	"cover_locked",
	"hidden",
	"favorite",
	"birth_date",
	"not_same",
)


def _snapshot(user: str, face_ids: list[str], person_ids: list[str]) -> dict:
	"""What a change is about to alter, so that it can be undone."""
	faces = (
		frappe.db.sql(
			"select name, person, locked, source, rejected from `tabLens Face` where name in %s and owner_user = %s",
			(tuple(face_ids), user),
			as_dict=True,
		)
		if face_ids
		else []
	)
	people = (
		frappe.db.sql(
			f"select {', '.join(PERSON_FIELDS)} from `tabLens Person` where name in %s and owner_user = %s",
			(tuple(set(person_ids)), user),
			as_dict=True,
		)
		if person_ids
		else []
	)
	return {"user": user, "faces": faces, "people": people, "created_faces": [], "created_persons": []}


def _keep(undo: dict) -> str:
	token = uuid.uuid4().hex
	frappe.cache.set_value(f"cloudy:faces:undo:{token}", undo, expires_in_sec=UNDO_SECONDS)
	return token


def undo(user: str, token: str) -> dict:
	"""Reverse one change (assignment, drawn face, "not a face") within 15 minutes, once."""
	key = f"cloudy:faces:undo:{token}"
	data = frappe.cache.get_value(key) if re.fullmatch(r"[0-9a-f]{32}", token or "") else None
	if not data or data.get("user") != user:
		raise ApiError(404, "not_found", "Nothing to undo")
	frappe.cache.delete_value(key)
	for p in data["people"]:
		if not frappe.db.exists("Lens Person", p["name"]):
			frappe.get_doc({"doctype": "Lens Person", **{k: p.get(k) for k in PERSON_FIELDS}}).db_insert()
	if data["created_faces"]:
		frappe.db.sql(
			"delete from `tabLens Face` where name in %s and owner_user = %s",
			(tuple(data["created_faces"]), user),
		)
	for f in data["faces"]:
		frappe.db.sql(
			"""update `tabLens Face` set person = %s, locked = %s, source = %s, rejected = %s
			where name = %s and owner_user = %s""",
			(f["person"], cint(f["locked"]), f["source"], cint(f["rejected"]), f["name"], user),
		)
	for name in data["created_persons"]:
		if not frappe.db.sql("select 1 from `tabLens Face` where person = %s limit 1", name):
			frappe.db.delete("Lens Person", {"name": name, "owner_user": user})
	_cleanup_people(user)
	update_covers(user)
	return {"restored": len(data["faces"]) + len(data["created_faces"])}


def _box(value) -> tuple[float, float, float, float]:
	try:
		x1, y1, x2, y2 = (float(v) for v in value)
	except TypeError, ValueError:
		x1 = y1 = x2 = y2 = -1.0
	if not (0 <= x1 < x2 <= 1 and 0 <= y1 < y2 <= 1 and x2 - x1 >= 0.01 and y2 - y1 >= 0.01):
		raise ApiError(
			400, "validation_error", "Invalid request", errors=[{"field": "box", "message": "invalid"}]
		)
	return x1, y1, x2, y2


def add_face(
	user: str, asset_id: str, box, person_id: str | None = None, new_name: str | None = None
) -> dict:
	"""A face the detector missed, drawn by the user on the photo (box relative to the upright photo).
	The face worker then makes its thumbnail and, when it finds the face in the box, its embedding."""
	asset = frappe.db.get_value(
		"Lens Asset", {"name": asset_id, "owner_user": user, "trashed": 0}, ["name", "kind"], as_dict=True
	)
	if not asset:
		raise ApiError(404, "not_found", "Not found")
	if asset.kind != "photo":
		raise ApiError(
			400, "validation_error", "Invalid request", errors=[{"field": "asset", "message": "photos only"}]
		)
	x1, y1, x2, y2 = _box(box)
	face = frappe.get_doc(
		{
			"doctype": "Lens Face",
			"owner_user": user,
			"asset": asset_id,
			"x1": x1,
			"y1": y1,
			"x2": x2,
			"y2": y2,
			"score": 1.0,
			"model": "manual",
			"source": "user",
			"locked": 0,
			"thumb": "",
		}
	)
	face.db_insert()
	if person_id or new_name:
		result = assign(user, [face.name], person_id, new_name)
		undo = frappe.cache.get_value(f"cloudy:faces:undo:{result['undo']}") or _snapshot(user, [], [])
		frappe.cache.delete_value(f"cloudy:faces:undo:{result['undo']}")
		undo["faces"] = []  # the face itself goes on undo
	else:
		undo = _snapshot(user, [], [])
	undo["created_faces"].append(face.name)
	return {"face": next(f for f in asset_faces(user, asset_id) if f["id"] == face.name), "undo": _keep(undo)}


def reject(user: str, face_ids: list[str]) -> dict:
	"""Not a face (or not a face worth keeping): hidden from People and kept hidden through rescans."""
	faces = frappe.db.sql(
		"select name, person from `tabLens Face` where name in %s and owner_user = %s for update",
		(tuple(face_ids), user),
		as_dict=True,
	)
	if not faces or len(faces) != len(set(face_ids)):
		raise ApiError(404, "not_found", "Not found")
	undo = _snapshot(user, [f.name for f in faces], [f.person for f in faces if f.person])
	frappe.db.sql(
		"update `tabLens Face` set rejected = 1, person = null, locked = 1, source = 'user' where name in %s",
		(tuple(f.name for f in faces),),
	)
	_cleanup_people(user)
	for p in {f.person for f in faces if f.person}:
		if frappe.db.exists("Lens Person", p):
			update_covers(user, p)
	return {"changed": len(faces), "undo": _keep(undo)}


def _crop_jobs() -> list[dict]:
	"""Drawn faces still without a thumbnail, grouped by photo (at most a few photos per claim)."""
	rows = frappe.db.sql(
		"""select f.name, f.asset, f.x1, f.y1, f.x2, f.y2, m.object_key from `tabLens Face` f
		join `tabLens Asset` a on a.name = f.asset join `tabCloudy Media Item` m on m.name = a.`blob`
		where f.model = 'manual' and f.thumb = '' and f.rejected = 0 and f.crop_attempts < %s and a.trashed = 0
			and find_in_set('preview', m.variants)
		order by f.creation limit 20 for update skip locked""",
		MAX_ATTEMPTS,
		as_dict=True,
	)
	jobs: dict[str, dict] = {}
	for r in rows:
		job = jobs.setdefault(
			r.asset,
			{
				"asset": r.asset,
				"key": r.object_key,
				"kind": "photo",
				"task": "crop",
				"contract": 2,
				"faces": [],
			},
		)
		job["faces"].append({"id": r.name, "box": [flt(r.x1), flt(r.y1), flt(r.x2), flt(r.y2)]})
	if rows:
		frappe.db.sql(
			"update `tabLens Face` set crop_attempts = crop_attempts + 1 where name in %s",
			(tuple(r.name for r in rows),),
		)
	return list(jobs.values())


def crop_report(b: dict) -> dict:
	"""Thumbnails (and embeddings, when the face was found in the box) of drawn faces."""
	users = set()
	for f in (b.get("faces") or [])[:50]:
		row = frappe.db.get_value(
			"Lens Face",
			{"name": f.get("id"), "asset": b.get("asset"), "model": "manual"},
			["name", "owner_user", "person"],
			as_dict=True,
		)
		thumb = f.get("thumb") or ""
		if not row or not THUMB_RE.fullmatch(thumb):
			continue
		values = {"thumb": thumb}
		if f.get("embedding") and _valid_embedding(f["embedding"]):
			values["embedding"] = f["embedding"]
		frappe.db.set_value("Lens Face", row.name, values, update_modified=False)
		users.add(row.owner_user)
		if row.person:
			update_covers(row.owner_user, row.person)
	for u in users:
		schedule_recognition(u)
	return {"accepted": True}


def search_people(user: str, q: str, limit: int = 8) -> list[dict]:
	q = q.strip().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
	rows = frappe.db.sql(
		"""select * from `tabLens Person` where owner_user = %s and label like %s
		order by hidden, label limit %s""",
		(user, f"%{q}%", cint(limit)),
		as_dict=True,
	)
	counts = _counts(user)
	links = _face_links(user, [r.cover_face for r in rows if r.cover_face])
	return [_view(r, counts, links) for r in rows]


def forget_assets(asset_ids: list[str]) -> None:
	"""Purged assets lose their faces (and people left without faces go too)."""
	if not asset_ids:
		return
	users = [
		r[0]
		for r in frappe.db.sql(
			"select distinct owner_user from `tabLens Face` where asset in %s", (tuple(asset_ids),)
		)
	]
	frappe.db.delete("Lens Face", {"asset": ["in", asset_ids]})
	for u in users:
		_cleanup_people(u)
		update_covers(u)


def reset_unnamed(user: str) -> int:
	"""Recognise again from scratch, keeping the user's work: automatic assignments to unnamed people are
	undone and those people removed; named people and faces the user placed or removed stay."""
	unnamed = [
		r[0]
		for r in frappe.db.sql(
			"select name from `tabLens Person` where owner_user = %s and (label is null or label = '')", user
		)
	]
	if unnamed:
		frappe.db.sql(
			"update `tabLens Face` set person = null where person in %s and source = 'auto' and locked = 0",
			(tuple(unnamed),),
		)
	_cleanup_people(user)
	schedule_recognition(user)
	return len(unnamed)


# --- administration ---------------------------------------------------------------------------------------


def admin_overview() -> dict:
	states = dict(
		frappe.db.sql(
			f"""select coalesce(nullif(a.faces_state, ''), 'new'), count(*) from `tabLens Asset` a
			where {ELIGIBLE} group by 1"""
		)
	)
	failed = frappe.db.sql(
		"""select a.name as id, a.owner_user as user, coalesce(nullif(u.full_name, ''), a.owner_user) as user_name,
			a.kind, a.faces_error as error, a.faces_attempts as attempts, a.modified
		from `tabLens Asset` a left join `tabUser` u on u.name = a.owner_user
		where a.faces_state = 'failed' order by a.modified desc limit 100""",
		as_dict=True,
	)
	libraries = frappe.db.sql(
		f"""select a.owner_user as user, coalesce(nullif(u.full_name, ''), a.owner_user) as user_name,
			sum(a.faces_state = 'done') as done, count(*) as total,
			(select count(*) from `tabLens Face` f where f.owner_user = a.owner_user) as faces,
			(select count(*) from `tabLens Person` p where p.owner_user = a.owner_user) as people
		from `tabLens Asset` a left join `tabUser` u on u.name = a.owner_user
		where {ELIGIBLE} group by a.owner_user order by total desc""",
		as_dict=True,
	)
	worker = frappe.cache.get_value(WORKER_KEY) or {}
	rate = frappe.db.sql(
		"select count(*) from `tabLens Asset` where faces_state = 'done' and faces_at > now() - interval 10 minute"
	)[0][0]
	return {
		"settings": settings(),
		"model": {
			"name": MODEL,
			"detection": "RetinaFace (SCRFD-10GF, InsightFace buffalo_l)",
			"recognition": "ArcFace ResNet-50 (WebFace600K, InsightFace buffalo_l)",
			"runtime": "ONNX Runtime, CPU",
			"embedding": DIM,
			"licence": "InsightFace models: non-commercial use only (personal library); runtime MIT",
		},
		"states": {k: cint(v) for k, v in states.items()},
		"failed": [{**f, "attempts": cint(f.attempts)} for f in failed],
		"libraries": [
			{
				**r,
				"done": cint(r.done),
				"total": cint(r.total),
				"faces": cint(r.faces),
				"people": cint(r.people),
			}
			for r in libraries
		],
		"worker": {
			**{k: v for k, v in worker.items() if k != "seen_at"},
			"seen_at": worker.get("seen_at"),
			"online": bool(worker.get("seen_at")) and time.time() - flt(worker.get("seen_at")) < 120,
		},
		"per_minute": round(cint(rate) / 10, 1),
	}


def admin_action(action: str, b: dict) -> dict:
	user = b.get("user") or None
	if action == "retry":
		return {"count": retry_failed()}
	if action == "scan":
		return {"count": queue(user=user, missing_only=True)}
	if action == "reprocess":
		return {"count": queue(user=user, ids=b.get("ids") or None, missing_only=False)}
	if action == "recognize":
		users = (
			[user]
			if user
			else [r[0] for r in frappe.db.sql("select distinct owner_user from `tabLens Face`")]
		)
		for u in users:
			schedule_recognition(u)
		return {"count": len(users)}
	if action == "reset":
		if not user:
			raise ApiError(
				400, "validation_error", "Invalid request", errors=[{"field": "user", "message": "required"}]
			)
		return {"count": reset_unnamed(user)}
	raise ApiError(404, "not_found", "Not found")
