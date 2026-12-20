"""People: face detection results, recognition (clustering) and their management.

The cloudy-faces worker (tools/faces) runs OpenCV Zoo's YuNet detector (MIT) and SFace recogniser
(Apache-2.0) on the CPU on each asset's upright preview, writes a small thumbnail per face to the asset's
derived directory and reports boxes and 128-dimension embeddings here. The weights allow public and
commercial distribution; InsightFace's (Immich's models) do not (D-163, docs/implementation/MODELS.md).
Nothing leaves the server; embeddings are never returned to clients.

Recognition (face_grouping.py, D-172) places faces without a person: a face joins a person only when
several of that person's faces agree within `max_distance` (cosine) and no other person is nearly as close;
a face with at least `min_faces` close faces, itself included, and no person among them (a "core" face) starts
a new one.
Uncertain faces stay unassigned. The user's corrections are constraints on it: a face taken off a person
never goes back to that person automatically, faces resembling it more than the person are not added
either, and faces the user placed are never moved. Existing groups are never reorganised automatically:
`review` proposes, the user decides. Libraries are processed separately: embeddings and people of one
account are never compared with another's.

Each person's picture is their best face (`update_covers`): the face worker rates every face's sharpness,
pose, exposure, size, detection confidence and framing (`quality`), and the most typical of the good ones
wins; a picture the user chose stays until they reset it or it is no longer theirs.
"""

from __future__ import annotations

import base64
import json
import re
import time
import uuid

import frappe
from cloudy_core import jobs
from cloudy_core.api.router import ApiError
from cloudy_core.apps import enabled as app_enabled
from cloudy_core.apps import when_enabled
from cloudy_core.storage import media
from frappe.utils import add_to_date, cint, flt, now_datetime

from cloudy_lens import face_grouping, lens_settings

MODEL = "yunet-sface"
DIM = 128
MAX_ATTEMPTS = 3
LEASE_MINUTES = 10
SETTINGS_KEY = "cloudy_lens_faces"
WORKER_KEY = "cloudy:faces:worker"
DEFAULTS = {
	"enabled": True,
	"paused": False,
	# Detection score: OpenCV Zoo's operating point for YuNet. Grouping (D-172, measured on LFW with
	# tests/perf/faces_bench.py): SFace's 1:1 verification point (0.637) let one look-alike pull a face into
	# a group; at 0.5 with two agreeing faces and a margin, precision 99.98 % for recall 99.6 %.
	"min_score": 0.9,
	"max_distance": 0.5,
	"min_faces": 3,
	"support": 2,
	"margin": 0.03,
	# Faces narrower than this on the preview never start a person (on LFW scaled to 28 px, impostor distances
	# do not fall, only genuine ones rise: the same distance applies, D-172).
	"small_px": 40,
	"small_distance": 0.5,
	# Persons whose average faces are this close are offered for merging (Immich's ratio to max_distance).
	"duplicate_distance": 0.48,
	# Worker: assets per claim, ONNX Runtime threads, seconds without work before models are unloaded.
	"batch": 4,
	"threads": 2,
	"idle_unload": 300,
}
LIMITS = {
	"min_score": (0.3, 0.99),
	"max_distance": (0.1, 1.0),
	"min_faces": (1, 20),
	"support": (1, 5),
	"margin": (0.0, 0.2),
	"small_px": (0, 200),
	"small_distance": (0.1, 1.0),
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
	lens_settings.save(SETTINGS_KEY, json.dumps(current))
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
	# A storage migration, or Lens turned off (D-189): no work, and not an outdated worker.
	if workers.migrating() or not app_enabled("lens"):
		return {"jobs": [], "paused": True, "config": _config(s)}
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
	if not rows and "quality" in allowed:  # the backlog is done: rate faces found by older workers
		return {"jobs": _quality_jobs(), "paused": False, "config": _config(s)}
	return {
		"jobs": [
			{"asset": r.name, "key": r.object_key, "kind": r.kind, "task": "faces", "contract": 1}
			for r in rows
		],
		"paused": False,
		"config": _config(s),
	}


QUALITY_BATCH = 64


def _quality_jobs() -> list[dict]:
	"""Faces without a rating, grouped by photo: their thumbnails are read, never previews (D-172)."""
	rows = frappe.db.sql(
		"""select f.name, f.asset, f.thumb, f.score, f.x1, f.x2, a.width, a.height, m.object_key
		from `tabLens Face` f join `tabLens Asset` a on a.name = f.asset
		join `tabCloudy Media Item` m on m.name = a.`blob`
		where f.quality_at is null and f.thumb <> '' and f.rejected = 0 and f.quality_attempts < %s
			and a.trashed = 0
		order by f.quality_attempts, f.creation limit %s for update skip locked""",
		(MAX_ATTEMPTS, QUALITY_BATCH),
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
				"task": "quality",
				"contract": 5,
				"faces": [],
			},
		)
		job["faces"].append(
			{
				"id": r.name,
				"thumb": r.thumb,
				"score": round(flt(r.score), 4),
				"px": round(_preview_px(flt(r.x2) - flt(r.x1), r.width, r.height), 1),
			}
		)
	if rows:
		frappe.db.sql(
			"update `tabLens Face` set quality_attempts = quality_attempts + 1 where name in %s",
			(tuple(r.name for r in rows),),
		)
	return list(jobs.values())


def quality_report(b: dict) -> dict:
	"""Ratings from the face worker ("quality" task); the people concerned get their best picture."""
	now = now_datetime()
	best: dict[tuple[str, str], float] = {}
	for f in (b.get("faces") or [])[:QUALITY_BATCH]:
		if f.get("quality") is None:
			continue  # unreadable thumbnail: tried again later, within the attempts
		row = frappe.db.get_value(
			"Lens Face",
			{"name": f.get("id"), "asset": b.get("asset")},
			["name", "owner_user", "person"],
			as_dict=True,
		)
		if not row:
			continue
		value = min(1.0, max(0.0, flt(f["quality"])))
		frappe.db.set_value(
			"Lens Face", row.name, {"quality": value, "quality_at": now}, update_modified=False
		)
		if row.person:
			best[(row.owner_user, row.person)] = max(value, best.get((row.owner_user, row.person), 0.0))
	# A picture is chosen again only when a new rating can beat it: choosing reads every embedding of the
	# person, which for groups of thousands of faces must not happen on every report (Production 2026-12-17).
	for (user, pid), value in best.items():
		p = frappe.db.get_value("Lens Person", pid, ["cover_face", "cover_manual"], as_dict=True)
		if not p or p.cover_manual:
			continue
		cover = (
			frappe.db.get_value("Lens Face", p.cover_face, ["quality", "quality_at"], as_dict=True)
			if p.cover_face
			else None
		)
		if cover and cover.quality_at and value <= flt(cover.quality):
			continue
		update_covers(user, pid)
	return {"accepted": True}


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
		quality = f.get("quality")
		found.append(
			{
				"box": box,
				"score": flt(f["score"]),
				"embedding": f["embedding"],
				"thumb": thumb,
				"quality": min(1.0, max(0.0, flt(quality))) if quality is not None else None,
			}
		)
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
		if f["quality"] is not None:  # contract-5 workers rate each face (older ones: measured later)
			values.update(quality=f["quality"], quality_at=now_datetime())
		else:
			values.update(quality=0, quality_at=None, quality_attempts=0)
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
		_forget_rejections(gone)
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
	jobs.enqueue_once(
		"cloudy_lens.faces.recognize",
		f"cloudy-faces-{user}",
		queue="long",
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


def _preview_px(width: float, aw, ah) -> float:
	"""A face's width in preview pixels (previews fit 1920 px), where SFace reads it."""
	aw, ah = cint(aw), cint(ah)
	if aw <= 0 or ah <= 0:
		return 1920 * flt(width)
	return flt(width) * min(1920, max(aw, ah)) * aw / max(aw, ah)


def _rules(s: dict) -> face_grouping.Rules:
	return face_grouping.Rules(
		max_distance=flt(s["max_distance"]),
		min_faces=cint(s["min_faces"]),
		support=cint(s["support"]),
		margin=flt(s["margin"]),
		small_distance=flt(s["small_distance"]),
	)


def _library(user: str) -> list:
	"""The library's faces that take part in recognition, oldest first."""
	return frappe.db.sql(
		"""select f.name, f.person, f.locked, f.embedding, f.x1, f.x2, a.width, a.height, a.archived
		from `tabLens Face` f join `tabLens Asset` a on a.name = f.asset
		where f.owner_user = %s and a.trashed = 0 and f.embedding is not null and f.embedding <> ''
			and f.rejected = 0
		order by f.creation, f.name""",
		user,
		as_dict=True,
	)


def _recognize(user: str) -> dict:
	import numpy as np

	s = settings()
	rows = _library(user)
	if not rows:
		return {"assigned": 0, "created": 0}
	started = time.monotonic()
	emb = _matrix(rows)
	ids = sorted({r.person for r in rows if r.person})
	number = {p: k for k, p in enumerate(ids)}
	person = np.array([number[r.person] if r.person else -1 for r in rows])
	index = {r.name: i for i, r in enumerate(rows)}
	# The user's corrections: faces they took off a person, by face and by person.
	blocked: dict[int, set[int]] = {}
	negatives: dict[int, list[int]] = {}
	ensure_rejections()
	for face, pid in frappe.db.sql(f"select face, person from `{REJECTS}` where owner_user = %s", user):
		i, p = index.get(str(face)), number.get(str(pid))
		if i is None or p is None:
			continue
		blocked.setdefault(i, set()).add(p)
		negatives.setdefault(p, []).append(i)
	small_px = flt(s["small_px"])
	constraints = face_grouping.Constraints(
		blocked=blocked,
		negatives={p: np.array(v) for p, v in negatives.items()},
		small=np.array([_preview_px(flt(r.x2) - flt(r.x1), r.width, r.height) < small_px for r in rows]),
		no_seed=np.array([bool(r.archived) for r in rows]),
	)
	todo = [i for i, r in enumerate(rows) if not r.person and not r.locked]
	placed = face_grouping.place(emb, person, todo, _rules(s), constraints)
	created: dict[int, str] = {}
	assigned: dict[str, str] = {}
	for i, p, new in placed:
		if new:
			created[p] = str(uuid.uuid4())
			frappe.get_doc(
				{"doctype": "Lens Person", "name": created[p], "owner_user": user, "cover_face": rows[i].name}
			).db_insert()
		assigned[rows[i].name] = created.get(p) or ids[p]
	for face, pid in assigned.items():
		# Only faces still unassigned and not held by the user (they may have edited meanwhile).
		frappe.db.sql(
			"update `tabLens Face` set person = %s where name = %s and person is null and locked = 0",
			(pid, face),
		)
	_cleanup_people(user)
	update_covers(user)
	frappe.db.commit()
	result = {
		"assigned": len(assigned),
		"created": len(created),
		"faces": len(rows),
		"unassigned": int((person < 0).sum()),
		"ms": round((time.monotonic() - started) * 1000),
	}
	frappe.cache.set_value(
		f"cloudy:faces:recognized:{user}", {**result, "at": time.time()}, expires_in_sec=86400
	)
	return result


def _cleanup_people(user: str) -> None:
	"""People without faces are removed (merged away, every face corrected or the photos deleted), with the
	corrections that named them."""
	frappe.db.sql(
		"""delete p from `tabLens Person` p where p.owner_user = %s
		and not exists (select 1 from `tabLens Face` f where f.person = p.name)""",
		user,
	)
	ensure_rejections()
	frappe.db.sql(
		f"""delete r from `{REJECTS}` r where r.owner_user = %s
		and not exists (select 1 from `tabLens Person` p where p.name = r.person)""",
		user,
	)


# Cover choice: a face's own quality (worker, 0-1) weighs most; how typical it is of the person (cosine
# distance to their average face) keeps a mistaken or unusual face from becoming the picture.
COVER_QUALITY = 0.65
COVER_TYPICAL = 0.35
VISIBLE = "a.trashed = 0 and a.hidden = 0 and a.locked = 0"


def _cover_choice(person_id: str) -> str | None:
	"""The person's best face for their picture among faces with a thumbnail in visible photos."""
	import numpy as np

	rows = frappe.db.sql(
		f"""select f.name, f.embedding, f.quality, f.quality_at, f.score, f.x1, f.x2, f.y1, f.y2, f.source
		from `tabLens Face` f join `tabLens Asset` a on a.name = f.asset
		where f.person = %s and {VISIBLE} and f.thumb <> '' and f.rejected = 0""",
		person_id,
		as_dict=True,
	)
	if not rows:
		return None
	with_emb = [r for r in rows if r.embedding]
	typical = {}
	if with_emb:
		emb = _matrix(with_emb)
		centre = emb.mean(axis=0)
		centre /= max(float(np.linalg.norm(centre)), 1e-12)
		for r, d in zip(with_emb, 1.0 - emb @ centre, strict=True):
			typical[r.name] = max(0.0, 1.0 - float(d) / 0.6)

	def rank(r) -> float:
		if r.quality_at:
			quality = flt(r.quality)
		else:  # not rated yet: detection confidence and size, as before quality was measured
			area = max(0.0, flt(r.x2) - flt(r.x1)) * max(0.0, flt(r.y2) - flt(r.y1))
			quality = 0.5 * flt(r.score) * min(1.0, (area / 0.04) ** 0.5)
		return COVER_QUALITY * quality + COVER_TYPICAL * typical.get(r.name, 0.5)

	return max(rows, key=rank).name


def _manual_cover_state(p) -> str:
	"""'use': the user's chosen face is shown; 'wait': it is in the trash, hidden or locked (it comes back
	when restored); 'gone': deleted or no longer this person's (the choice is dropped)."""
	if not p.cover_manual:
		return "gone"
	face = frappe.db.sql(
		"""select f.person, f.thumb, f.rejected, a.trashed, a.hidden, a.locked from `tabLens Face` f
		join `tabLens Asset` a on a.name = f.asset where f.name = %s""",
		p.cover_manual,
		as_dict=True,
	)
	if not face or face[0].person != p.name or face[0].rejected or not face[0].thumb:
		return "gone"
	f = face[0]
	return "wait" if (f.trashed or f.hidden or f.locked) else "use"


def update_covers(user: str, person: str | None = None) -> None:
	"""Each person's picture: the face the user chose while it is available, else the best one
	(`_cover_choice`). A choice whose photo is in the trash comes back when the photo is restored."""
	cond, params = (
		("and p.name = %(person)s", {"user": user, "person": person}) if person else ("", {"user": user})
	)
	people = frappe.db.sql(
		f"""select p.name, p.cover_face, p.cover_locked, p.cover_manual from `tabLens Person` p
		where p.owner_user = %(user)s {cond}""",
		params,
		as_dict=True,
	)
	for p in people:
		state = _manual_cover_state(p) if p.cover_manual else "gone"
		if state == "use":
			values = {"cover_face": p.cover_manual, "cover_locked": 1}
		else:
			values = {"cover_face": _cover_choice(p.name), "cover_locked": int(state == "wait")}
			if state == "gone" and p.cover_manual:
				values["cover_manual"] = None
		if any((p.get(k) or None) != (v or None) for k, v in values.items()):
			frappe.db.set_value("Lens Person", p.name, values, update_modified=False)


def assets_changed(user: str, asset_ids: list[str]) -> None:
	"""Photos went to the trash, came back, or were hidden: the pictures of the people in them follow."""
	if not asset_ids:
		return
	for (pid,) in frappe.db.sql(
		"select distinct person from `tabLens Face` where asset in %s and person is not null",
		(tuple(asset_ids),),
	):
		update_covers(user, pid)


# --- corrections ------------------------------------------------------------------------------------------
# "Not this person" is remembered per face and person (a negative constraint for recognition), in a table
# of its own: a composite key and nothing to edit by hand. It survives rescans (a rescan keeps the face
# record when the face is found again), restarts and updates; merging moves it to the merged person.

REJECTS = "cloudy_lens_face_reject"


def ensure_rejections() -> None:
	frappe.db.sql_ddl(
		f"""create table if not exists `{REJECTS}` (
			face varchar(140) character set ascii collate ascii_general_ci not null,
			person varchar(140) character set ascii collate ascii_general_ci not null,
			owner_user varchar(140) not null,
			created datetime(6) not null,
			primary key (face, person),
			key person (person),
			key owner_user (owner_user)
		) engine=InnoDB"""
	)


def _reject_pairs(user: str, pairs: list[tuple[str, str]]) -> None:
	if not pairs:
		return
	ensure_rejections()
	now = now_datetime()
	for face, pid in pairs:
		frappe.db.sql(
			f"insert ignore into `{REJECTS}` (face, person, owner_user, created) values (%s, %s, %s, %s)",
			(face, pid, user, now),
		)


def _rejections_of(face_ids: list[str]) -> list[dict]:
	if not face_ids:
		return []
	ensure_rejections()
	return frappe.db.sql(
		f"select face, person, owner_user, created from `{REJECTS}` where face in %s",
		(tuple(face_ids),),
		as_dict=True,
	)


def _rejections_about(person_ids: list[str]) -> list[dict]:
	ensure_rejections()
	return frappe.db.sql(
		f"select face, person, owner_user, created from `{REJECTS}` where person in %s",
		(tuple(person_ids),),
		as_dict=True,
	)


def _forget_rejections(face_ids: list[str]) -> None:
	if face_ids:
		ensure_rejections()
		frappe.db.sql(f"delete from `{REJECTS}` where face in %s", (tuple(face_ids),))


def correct(
	user: str,
	person_id: str,
	asset_ids: list[str],
	action: str,
	target: str | None = None,
	name: str | None = None,
) -> dict:
	"""Corrections from a person's photos: the faces of this person in the chosen photos (never the photos,
	never the other people in them) are taken off the person ("remove"), moved to another person ("move")
	or to a new one ("new"), or one of them becomes the person's picture ("cover")."""
	p = _person(user, person_id, lock=True)
	faces = frappe.db.sql(
		"""select f.name, f.asset, f.quality, f.quality_at, f.score from `tabLens Face` f
		where f.person = %s and f.owner_user = %s and f.asset in %s and f.rejected = 0 for update""",
		(p.name, user, tuple(dict.fromkeys(asset_ids))),
		as_dict=True,
	)
	if not faces:
		raise ApiError(404, "not_found", "This person is not in the chosen photos")
	if action == "cover":
		if len({f.asset for f in faces}) != 1:
			raise ApiError(
				400, "validation_error", "Invalid request", errors=[{"field": "ids", "message": "one photo"}]
			)
		best = max(faces, key=lambda f: flt(f.quality) if f.quality_at else flt(f.score) / 2)
		answer = update_person(user, p.name, {"cover_face": best.name})
		return {
			"changed": 1,
			"person": {k: v for k, v in answer.items() if k != "undo"},
			"undo": answer["undo"],
		}
	ids = [f.name for f in faces]
	if action == "remove":  # off this person for good; free to be recognised as someone else
		result = assign(user, ids, None)
	elif action in ("move", "new"):
		if action == "move" and (not target or target == p.name):
			raise ApiError(
				400,
				"validation_error",
				"Invalid request",
				errors=[{"field": "target", "message": "required"}],
			)
		result = assign(
			user, ids, target if action == "move" else None, (name or "") if action == "new" else None
		)
		# The move also records that these faces are not the person they left (undo removes it again: the
		# undo snapshot was taken before).
		_reject_pairs(user, [(f, p.name) for f in ids])
	else:
		raise ApiError(
			400, "validation_error", "Invalid request", errors=[{"field": "action", "message": "unknown"}]
		)
	gone = not frappe.db.exists("Lens Person", p.name)
	return {
		**result,
		"assets": len({f.asset for f in faces}),
		"source": None if gone else person(user, p.name),
	}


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
		"cover": "manual" if p.cover_manual else "auto",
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
	# A cover change can be undone like the other corrections (the person's fields as they were).
	undo = (
		_snapshot(user, [], [p.name], whole_people=True)
		if b.get("cover_face") or b.get("cover_auto")
		else None
	)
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
		face = frappe.db.sql(
			f"""select f.person, f.thumb from `tabLens Face` f join `tabLens Asset` a on a.name = f.asset
			where f.name = %s and f.rejected = 0 and {VISIBLE}""",
			b["cover_face"],
			as_dict=True,
		)
		if not face or face[0].person != p.name or not face[0].thumb:
			raise ApiError(
				400,
				"validation_error",
				"Invalid request",
				errors=[{"field": "cover_face", "message": "not this person's face"}],
			)
		values.update(cover_face=b["cover_face"], cover_manual=b["cover_face"], cover_locked=1)
	elif b.get("cover_auto"):  # back to the automatic choice
		values.update(cover_manual=None, cover_locked=0)
	if values:
		frappe.db.set_value("Lens Person", p.name, values)
	if b.get("cover_auto"):
		update_covers(user, p.name)
	view = person(user, person_id)
	return {**view, "undo": _keep(undo)} if undo else view


def merge(user: str, target_id: str, source_ids: list[str]) -> dict:
	"""Move every face of the sources to the target and remove the sources (Immich's merge)."""
	target = _person(user, target_id, lock=True)
	sources = [s for s in dict.fromkeys(source_ids) if s != target.name]
	for sid in sources:
		_person(user, sid)  # every source is the user's before anything moves
	moved = (
		[
			r[0]
			for r in frappe.db.sql(
				"select name from `tabLens Face` where person in %s and owner_user = %s",
				(tuple(sources), user),
			)
		]
		if sources
		else []
	)
	undo = _snapshot(user, moved, [target.name, *sources], whole_people=True)
	for sid in sources:
		src = _person(user, sid, lock=True)
		frappe.db.sql("update `tabLens Face` set person = %s where person = %s", (target.name, src.name))
		ensure_rejections()  # "not this person" said of a merged person holds for the merged one
		frappe.db.sql(f"update ignore `{REJECTS}` set person = %s where person = %s", (target.name, src.name))
		frappe.db.sql(f"delete from `{REJECTS}` where person = %s", src.name)
		if not target.label and src.label:
			frappe.db.set_value("Lens Person", target.name, "label", src.label)
			target.label = src.label
		frappe.db.delete("Lens Person", src.name)
	_cleanup_people(user)
	not_same = set(json.loads(target.not_same or "[]")) - set(sources)
	frappe.db.set_value("Lens Person", target.name, "not_same", json.dumps(sorted(not_same)))
	update_covers(user, target.name)
	return {**person(user, target.name), "undo": _keep(undo)}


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
	(person_id None and no name: "not this person", remembered). Either way the faces are the user's
	decision from now on."""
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
	if target:
		ensure_rejections()
		frappe.db.sql(f"delete from `{REJECTS}` where person = %s and face in %s", (target, tuple(face_ids)))
	if target:
		frappe.db.sql(
			"update `tabLens Face` set person = %s, source = 'user', locked = 0 where name in %s",
			(target, tuple(face_ids)),
		)
	else:
		# "Not this person": remembered for that person; the face stays free for anyone else. A face that
		# had nobody is the user's "leave it": recognition no longer places it.
		_reject_pairs(user, [(f.name, f.person) for f in faces if f.person])
		frappe.db.sql(
			"""update `tabLens Face` set locked = if(person is null, 1, 0), person = null, source = 'user'
			where name in %s""",
			(tuple(face_ids),),
		)
		schedule_recognition(user)
	_cleanup_people(user)
	for p in affected:
		if frappe.db.exists("Lens Person", p):
			update_covers(user, p)
	return {"person": person(user, target) if target else None, "changed": len(faces), "undo": _keep(undo)}


# --- manual faces and undo --------------------------------------------------------------------------------

UNDO_SECONDS = 15 * 60
UNDOS = "cloudy_lens_face_undo"


def ensure_undos() -> None:
	"""Undo of corrections, kept in the database (not the cache) so a restart does not lose a merge's way back."""
	frappe.db.sql_ddl(
		f"""create table if not exists `{UNDOS}` (
			token char(32) character set ascii not null primary key,
			owner_user varchar(140) not null,
			data longtext not null,
			expires datetime(6) not null,
			key expires (expires)
		) engine=InnoDB default charset=utf8mb4 collate=utf8mb4_unicode_ci"""
	)


def expire_undos() -> None:
	ensure_undos()
	frappe.db.sql(f"delete from `{UNDOS}` where expires < %s", now_datetime())


PERSON_FIELDS = (
	"name",
	"owner_user",
	"label",
	"cover_face",
	"cover_locked",
	"cover_manual",
	"hidden",
	"favorite",
	"birth_date",
	"not_same",
)


def _snapshot(user: str, face_ids: list[str], person_ids: list[str], whole_people: bool = False) -> dict:
	"""What a change is about to alter, so that it can be undone. With whole_people (merge, cover), the
	people's own fields and every "not this person" said about them are put back too."""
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
	return {
		"user": user,
		"faces": faces,
		"people": people,
		"rejections": [{**r, "created": str(r["created"])} for r in _rejections_of([f.name for f in faces])],
		"created_faces": [],
		"created_persons": [],
		"whole_people": whole_people,
		"person_rejections": [
			{**r, "created": str(r["created"])}
			for r in (_rejections_about([p["name"] for p in people]) if whole_people and people else [])
		],
	}


def _keep(undo: dict) -> str:
	ensure_undos()
	token = uuid.uuid4().hex
	frappe.db.sql(
		f"insert into `{UNDOS}` (token, owner_user, data, expires) values (%s, %s, %s, %s)",
		(
			token,
			undo["user"],
			json.dumps(undo, default=str),
			add_to_date(now_datetime(), seconds=UNDO_SECONDS),
		),
	)
	return token


def _take_undo(user: str, token: str) -> dict | None:
	"""The undo once (it is removed as it is taken), only by its owner and while it is valid."""
	if not re.fullmatch(r"[0-9a-f]{32}", token or ""):
		return None
	ensure_undos()
	row = frappe.db.sql(
		f"select data from `{UNDOS}` where token = %s and owner_user = %s and expires >= %s for update",
		(token, user, now_datetime()),
	)
	if not row:
		return None
	frappe.db.sql(f"delete from `{UNDOS}` where token = %s", token)
	return json.loads(row[0][0])


def undo(user: str, token: str) -> dict:
	"""Reverse one change (assignment, drawn face, "not a face") within 15 minutes, once."""
	data = _take_undo(user, token)
	if not data or data.get("user") != user:
		raise ApiError(404, "not_found", "Nothing to undo")
	for p in data["people"]:
		if not frappe.db.exists("Lens Person", p["name"]):
			frappe.get_doc({"doctype": "Lens Person", **{k: p.get(k) for k in PERSON_FIELDS}}).db_insert()
		elif data.get("whole_people"):
			frappe.db.set_value(
				"Lens Person",
				p["name"],
				{k: p.get(k) for k in PERSON_FIELDS if k not in ("name", "owner_user")},
				update_modified=False,
			)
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
	if data["faces"]:  # "not this person" goes back to what it was
		_forget_rejections([f["name"] for f in data["faces"]])
		for r in data.get("rejections") or []:
			_reject_pairs(user, [(r["face"], r["person"])])
	if data.get("whole_people") and data["people"]:
		ensure_rejections()
		frappe.db.sql(
			f"delete from `{REJECTS}` where person in %s and owner_user = %s",
			(tuple(p["name"] for p in data["people"]), user),
		)
		for r in data.get("person_rejections") or []:
			_reject_pairs(user, [(r["face"], r["person"])])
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
		undo = _take_undo(user, result["undo"]) or _snapshot(user, [], [])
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
		if f.get("quality") is not None:
			values.update(quality=min(1.0, max(0.0, flt(f["quality"]))), quality_at=now_datetime())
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
	_forget_rejections(
		[
			r[0]
			for r in frappe.db.sql("select name from `tabLens Face` where asset in %s", (tuple(asset_ids),))
		]
	)
	frappe.db.delete("Lens Face", {"asset": ["in", asset_ids]})
	for u in users:
		_cleanup_people(u)
		update_covers(u)


# --- reassessment of automatic groups (D-172) -------------------------------------------------------------
# Groups formed under the former single-link rule can hold several people. Only on request: the user checks
# one person ("Check this group", request_review in the background, with Undo); an administrator may check every untouched
# group of a library (regroup; never started automatically). The current rule is applied to the person's own
# faces: the coherent part with the user's confirmed faces (else the largest) stays the person (same id);
# other coherent parts become people of their own; automatic faces belonging to no part are left unassigned.
# Faces the user placed never move, people are never deleted, embeddings and photos are not touched, and
# every move is journaled so it can be reverted (regroup_revert).

REGROUP = "cloudy_lens_face_regroup"
REGROUP_KEY = "cloudy_lens_faces_regroup"  # global default: {user: run} of runs not finished


def ensure_regroup() -> None:
	frappe.db.sql_ddl(
		f"""create table if not exists `{REGROUP}` (
			run varchar(32) character set ascii collate ascii_general_ci not null,
			owner_user varchar(140) not null,
			kind varchar(8) not null,
			face varchar(140) character set ascii collate ascii_general_ci not null,
			before_person varchar(140) character set ascii collate ascii_general_ci not null,
			after_person varchar(140) character set ascii collate ascii_general_ci null,
			created datetime(6) not null,
			primary key (run, kind, face),
			key run_before (run, before_person)
		) engine=InnoDB"""
	)


def _pending_regroups() -> dict:
	raw = frappe.db.get_global(REGROUP_KEY)
	return json.loads(raw) if raw else {}


def request_regroup(user: str) -> str:
	"""Start (or continue) a reassessment of the user's untouched automatic groups in the background."""
	pending = _pending_regroups()
	run = pending.get(user) or now_datetime().strftime("%Y%m%d%H%M%S")
	pending[user] = run
	frappe.db.set_global(REGROUP_KEY, json.dumps(pending))
	jobs.enqueue_once(
		"cloudy_lens.faces.regroup",
		f"cloudy-faces-regroup-{user}",
		queue="long",
		timeout=3600,
		enqueue_after_commit=True,
		user=user,
		run=run,
	)
	return run


@when_enabled("lens")
def resume_regroups() -> None:
	"""Cron: runs interrupted by a restart or an update continue."""
	for user in _pending_regroups():
		request_regroup(user)


def _untouched_people(user: str) -> list[str]:
	ensure_rejections()
	return frappe.db.sql_list(
		f"""select p.name from `tabLens Person` p where p.owner_user = %s
			and ifnull(p.label, '') = '' and p.favorite = 0 and p.hidden = 0 and p.birth_date is null
			and ifnull(p.cover_manual, '') = ''
			and not exists (select 1 from `tabLens Face` f where f.person = p.name
				and (f.source = 'user' or f.locked = 1))
			and not exists (select 1 from `{REJECTS}` r where r.person = p.name)
		order by p.name""",
		user,
	)


REVIEWS = "cloudy_lens_face_review"
REVIEW_STALE_MINUTES = 10  # a running review not heard from for this long is resumed by the cron


def ensure_reviews() -> None:
	"""Group checks asked by users: one row per run; `active` is 1 while it runs (unique per person, so two
	checks of one person never overlap) and NULL afterwards."""
	frappe.db.sql_ddl(
		f"""create table if not exists `{REVIEWS}` (
			run char(32) character set ascii collate ascii_general_ci not null primary key,
			owner_user varchar(140) not null,
			person varchar(140) character set ascii collate ascii_general_ci not null,
			active tinyint null,
			state varchar(12) not null,
			done int not null default 0,
			total int not null default 0,
			result text null,
			error varchar(300) null,
			seen tinyint not null default 0,
			created datetime(6) not null,
			updated datetime(6) not null,
			unique key person_active (person, active),
			key owner_user (owner_user)
		) engine=InnoDB"""
	)


def _retry(fn, attempts: int = 5):
	"""Run a short write transaction again when MariaDB reports a conflict with a concurrent writer (face
	ratings, recognition, the user's own edits): snapshot conflicts (1020), deadlocks and lock waits."""
	for attempt in range(attempts):
		try:
			return fn()
		except frappe.QueryDeadlockError, frappe.QueryTimeoutError:
			frappe.db.rollback()
			if attempt == attempts - 1:
				raise
			time.sleep(0.3 * (attempt + 1))


def _review_plan(pid: str, s: dict, progress=None) -> dict:
	"""What a check would change, computed from the stored embeddings only (no photo is read, nothing is
	written): the part holding the user's confirmed faces (else the largest) stays the person; other parts
	become new people; automatic faces fitting no part are left unassigned. Faces the user placed, held
	faces and the person's chosen picture never move."""
	import numpy as np

	rows = frappe.db.sql(
		"""select f.name, f.embedding, f.source, f.locked, f.x1, f.x2, a.width, a.height, a.archived
		from `tabLens Face` f join `tabLens Asset` a on a.name = f.asset
		where f.person = %s and a.trashed = 0 and f.embedding is not null and f.embedding <> ''
		order by f.creation, f.name""",
		pid,
		as_dict=True,
	)
	cover_manual = frappe.db.get_value("Lens Person", pid, "cover_manual")
	plan = {"faces": len(rows), "moves": {}}  # moves: group number (-1: nobody) -> face names
	if len(rows) <= cint(s["min_faces"]):
		return plan
	small_px = flt(s["small_px"])
	labels = face_grouping.split(
		_matrix(rows),
		_rules(s),
		face_grouping.Constraints(
			small=np.array([_preview_px(flt(r.x2) - flt(r.x1), r.width, r.height) < small_px for r in rows]),
			no_seed=np.array([bool(r.archived) for r in rows]),
		),
		progress,
	).tolist()
	confirmed = [k for r, k in zip(rows, labels, strict=True) if r.source == "user" and k >= 0]
	keep = max(set(confirmed), key=confirmed.count) if confirmed else 0
	if keep not in labels:
		return plan  # no coherent part: the group is left as it is
	for r, k in zip(rows, labels, strict=True):
		if k != keep and r.source == "auto" and not r.locked and r.name != cover_manual:
			plan["moves"].setdefault(k, []).append(r.name)
	return plan


def _review_apply(user: str, pid: str, run: str, plan: dict, job: bool = False) -> dict:
	"""Apply a plan in one transaction: the person's movable faces are locked first (so the reads are
	current), only faces still automatic and still this person's move, and the journal lists exactly what
	moved. All or nothing: an interruption before the commit changes nothing."""

	def apply() -> dict:
		frappe.db.rollback()  # a fresh transaction: nothing read earlier can conflict
		if not frappe.db.sql("select name from `tabLens Person` where name = %s for update", pid):
			raise ApiError(404, "not_found", "Not found")
		current = set(
			frappe.db.sql_list(
				"""select name from `tabLens Face` where person = %s and source = 'auto' and locked = 0
				for update""",
				pid,
			)
		)
		now = now_datetime()
		journal = [(run, user, "person", pid, pid, pid, now)]
		moved = freed = 0
		for k, names in sorted(plan["moves"].items()):
			names = [n for n in names if n in current]
			if not names:
				continue
			target = None
			if k >= 0:
				target = str(uuid.uuid4())
				frappe.get_doc(
					{"doctype": "Lens Person", "name": target, "owner_user": user, "cover_face": names[0]}
				).db_insert()
				journal.append((run, user, "person", target, pid, target, now))
			for i in range(0, len(names), 500):
				frappe.db.sql(
					"update `tabLens Face` set person = %s where name in %s",
					(target, tuple(names[i : i + 500])),
				)
			journal += [(run, user, "face", n, pid, target, now) for n in names]
			moved += len(names) if target else 0
			freed += 0 if target else len(names)
		for i in range(0, len(journal), 500):
			part = journal[i : i + 500]
			frappe.db.sql(
				f"""insert ignore into `{REGROUP}` (run, owner_user, kind, face, before_person, after_person, created)
				values {", ".join(["(%s, %s, %s, %s, %s, %s, %s)"] * len(part))}""",
				[v for row in part for v in row],
			)
		result = {
			"split": bool(moved or freed),
			"moved": moved,
			"unassigned": freed,
			"people": len(journal) - moved - freed - 1,
		}
		if job:
			frappe.db.sql(
				f"update `{REVIEWS}` set state = 'finishing', result = %s, updated = %s where run = %s",
				(json.dumps(result), now, run),
			)
		frappe.db.commit()
		return result

	return _retry(apply)


def _review_finish(user: str, pid: str, run: str) -> None:
	"""After a check: the pictures of the people concerned, and people left without faces removed (only
	those of this run). Repeatable."""
	created = frappe.db.sql_list(
		f"select face from `{REGROUP}` where run = %s and kind = 'person' and face <> before_person", run
	)
	for p in [pid, *created]:
		if frappe.db.exists("Lens Person", p):
			_retry(lambda p=p: (update_covers(user, p), frappe.db.commit()))
	if created:
		_retry(
			lambda: (
				frappe.db.sql(
					"""delete p from `tabLens Person` p where p.name in %s
					and not exists (select 1 from `tabLens Face` f where f.person = p.name)""",
					(tuple(created),),
				),
				frappe.db.commit(),
			)
		)


def _review_view(row) -> dict:
	result = json.loads(row.result) if row.result else None
	return {
		"run": row.run,
		"state": row.state,
		"active": bool(row.active),
		"done": cint(row.done),
		"total": cint(row.total),
		"result": result,
		"error": row.error,
		"seen": bool(row.seen),
		"undo": row.state == "done" and bool(result and result.get("split")),
		"updated_at": row.updated,
	}


def review_status(user: str, person_id: str) -> dict:
	"""The latest check of a person (none: {"state": null})."""
	_person(user, person_id)
	ensure_reviews()
	rows = frappe.db.sql(
		f"select * from `{REVIEWS}` where person = %s and owner_user = %s order by created desc limit 1",
		(person_id, user),
		as_dict=True,
	)
	return _review_view(rows[0]) if rows else {"state": None, "active": False}


def request_review(user: str, person_id: str) -> dict:
	"""Start checking a person's group in the background (the user's request, never automatic). A check
	already running for this person is returned instead of starting another."""
	p = _person(user, person_id)
	ensure_reviews()
	running = frappe.db.sql(f"select run from `{REVIEWS}` where person = %s and active = 1", p.name)
	if running:
		return review_status(user, p.name)
	run = uuid.uuid4().hex
	now = now_datetime()
	total = cint(frappe.db.sql("select count(*) from `tabLens Face` where person = %s", p.name)[0][0])
	try:
		frappe.db.sql(
			f"""insert into `{REVIEWS}` (run, owner_user, person, active, state, done, total, created, updated)
			values (%s, %s, %s, 1, 'queued', 0, %s, %s, %s)""",
			(run, user, p.name, total, now, now),
		)
	except Exception as e:
		if not frappe.db.is_duplicate_entry(e):
			raise
		return review_status(user, p.name)  # another request started one at the same moment
	_enqueue_review(run)
	return review_status(user, p.name)


def _enqueue_review(run: str) -> None:
	jobs.enqueue_once(
		"cloudy_lens.faces.run_review",
		f"cloudy-faces-review-{run}",
		queue="default",  # not behind long library scans (duplicates, purges); a check takes seconds
		timeout=3600,
		enqueue_after_commit=True,
		run=run,
	)


def run_review(run: str) -> dict | None:
	"""Background job of a check: plan (progress written as it goes), apply atomically, finish. Safe to run
	again after an interruption: before the apply nothing has changed and the plan is computed again; after
	it only the finishing steps run."""
	ensure_reviews()
	ensure_regroup()
	rows = frappe.db.sql(f"select * from `{REVIEWS}` where run = %s", run, as_dict=True)
	if not rows or not rows[0].active:
		return None
	job = rows[0]
	key = frappe.cache.make_key(f"cloudy:faces:review:{job.person}")
	if not frappe.cache.set(key, 1, nx=True, ex=900):
		return None  # this person's check is running in another worker

	def mark(**values) -> None:
		values["updated"] = now_datetime()
		frappe.db.sql(
			f"update `{REVIEWS}` set {', '.join(f'{k} = %s' for k in values)} where run = %s",
			(*values.values(), run),
		)
		frappe.db.commit()
		frappe.cache.set(key, 1, ex=900)

	try:
		if job.state != "finishing":
			mark(state="computing", done=0)
			last = [0.0]

			def progress(done: int, total: int) -> None:
				if time.monotonic() - last[0] >= 1.0:
					last[0] = time.monotonic()
					mark(done=done, total=total)

			plan = _review_plan(job.person, settings(), progress)
			frappe.db.rollback()  # end the reading transaction before writing
			mark(state="applying", done=plan["faces"], total=plan["faces"])
			_review_apply(job.owner_user, job.person, run, plan, job=True)
		_review_finish(job.owner_user, job.person, run)
		mark(state="done", active=None)
		_notify_review(run)
		frappe.logger("cloudy").info(f"faces_review run={run} faces={job.total}")
		return {"run": run}
	except ApiError:
		frappe.db.rollback()
		mark(state="failed", active=None, error="person no longer exists")
	except Exception as e:
		frappe.db.rollback()
		state = frappe.db.sql(f"select state from `{REVIEWS}` where run = %s", run)
		if state and state[0][0] == "finishing":
			raise  # the change is saved; the cron finishes it
		mark(state="failed", active=None, error=f"{type(e).__name__}"[:300])
		raise
	finally:
		frappe.cache.delete(key)


def _notify_review(run: str) -> None:
	"""Tells the owner a check finished (it runs in the background; they may have left the page). Never fails
	the check."""
	from cloudy_core import notifications

	row = frappe.db.sql(
		f"select owner_user, person, result from `{REVIEWS}` where run = %s", run, as_dict=True
	)
	if not row:
		return
	result = json.loads(row[0].result or "{}")
	kind = "lens.people.check_changed" if result.get("split") else "lens.people.check_clean"
	notifications.notify(row[0].owner_user, kind, link=f"/lens/people/{row[0].person}")


@when_enabled("lens")
def resume_reviews() -> None:
	"""Cron: checks interrupted by a restart or an update (not heard from for a while) continue."""
	ensure_reviews()
	stale = add_to_date(now_datetime(), minutes=-REVIEW_STALE_MINUTES)
	for (run,) in frappe.db.sql(f"select run from `{REVIEWS}` where active = 1 and updated < %s", stale):
		_enqueue_review(run)


def dismiss_review(user: str, run: str) -> None:
	ensure_reviews()
	frappe.db.sql(f"update `{REVIEWS}` set seen = 1 where run = %s and owner_user = %s", (run, user))


def review_undo(user: str, run: str) -> dict:
	"""Undo a finished check (one statement; faces changed since by the user or recognition stay)."""
	if not re.fullmatch(r"[0-9a-f]{32}", run or ""):
		raise ApiError(404, "not_found", "Nothing to undo")
	ensure_reviews()
	job = frappe.db.sql(f"select state from `{REVIEWS}` where run = %s and owner_user = %s", (run, user))
	if job and job[0][0] != "done":
		raise ApiError(409, "review_not_done", "The check has not finished")
	result = regroup_revert(user, run)
	if job:
		frappe.db.sql(
			f"update `{REVIEWS}` set state = 'undone', seen = 1, updated = %s where run = %s",
			(now_datetime(), run),
		)
	return result


def regroup(user: str, run: str) -> dict:
	"""Every untouched group of a library (administration only, never automatic); resumable per person."""
	key = frappe.cache.make_key(f"cloudy:faces:regroup:{user}")
	if not frappe.cache.set(key, 1, nx=True, ex=3600):
		return {"skipped": True}
	try:
		ensure_regroup()
		s = settings()
		done = set(
			frappe.db.sql_list(f"select face from `{REGROUP}` where run = %s and kind = 'person'", run)
		)
		checked = split_people = moved = freed = 0
		for pid in _untouched_people(user):
			if pid in done:
				continue
			plan = _review_plan(pid, s)
			r = _review_apply(user, pid, run, plan)
			_review_finish(user, pid, run)
			split_people += r["split"]
			moved, freed = moved + r["moved"], freed + r["unassigned"]
			checked += 1
		pending = _pending_regroups()
		pending.pop(user, None)
		frappe.db.set_global(REGROUP_KEY, json.dumps(pending))
		frappe.db.commit()
		result = {"run": run, "checked": checked, "split": split_people, "moved": moved, "unassigned": freed}
		frappe.logger("cloudy").info("faces_regroup " + json.dumps(result))
		return result
	finally:
		frappe.cache.delete(key)


def regroup_revert(user: str, run: str) -> dict:
	"""Put back what a check moved, where nothing changed since (the user's edits stay). One statement,
	retried on conflicts with concurrent writers."""
	ensure_regroup()

	def revert() -> dict:
		frappe.db.rollback()
		frappe.db.sql(
			f"""update `tabLens Face` f join `{REGROUP}` r
				on r.face = f.name and r.run = %s and r.kind = 'face' and r.owner_user = %s
			join `tabLens Person` p on p.name = r.before_person
			set f.person = r.before_person
			where f.source = 'auto' and f.locked = 0 and f.person <=> r.after_person""",
			(run, user),
		)
		restored = max(0, frappe.db._cursor.rowcount)
		frappe.db.commit()
		return {"restored": restored}

	result = _retry(revert)
	before = frappe.db.sql_list(
		f"select distinct before_person from `{REGROUP}` where run = %s and kind = 'person' and owner_user = %s",
		(run, user),
	)
	for pid in before:
		_review_finish(user, pid, run)
	return result


def forget_user(user: str) -> None:
	"""Account deletion: the user's rejections, check journal and group checks."""
	ensure_rejections()
	ensure_regroup()
	ensure_reviews()
	for table in (REJECTS, REGROUP, REVIEWS):
		frappe.db.sql(f"delete from `{table}` where owner_user = %s", user)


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
			"detection": "YuNet (OpenCV Zoo, face_detection_yunet_2023mar)",
			"recognition": "SFace (OpenCV Zoo, face_recognition_sface_2021dec)",
			"runtime": "OpenCV DNN, CPU",
			"embedding": DIM,
			"licence": "YuNet MIT, SFace Apache-2.0: public and commercial distribution allowed",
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
	if action in ("regroup", "regroup_revert"):
		if not user:
			raise ApiError(
				400, "validation_error", "Invalid request", errors=[{"field": "user", "message": "required"}]
			)
		if action == "regroup":
			return {"run": request_regroup(user)}
		return regroup_revert(user, str(b.get("run") or ""))
	raise ApiError(404, "not_found", "Not found")
