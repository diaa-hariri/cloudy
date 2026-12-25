"""Media processing state for stored photos and videos (one Cloudy Media Item per Blob).

The cloudy-media worker claims pending items with a lease, reads the object read-only, writes
derived images to `derived/` and reports metadata back. Apps learn about results through the
`cloudy_media_ready` hook (called with `blob` and the item) inside the reporting transaction.
Derived images are served by cloudy-transfer for tokens from `derived_link`.
"""

from __future__ import annotations

import json
import math
import re
import time
import uuid

import frappe
from frappe.utils import add_to_date, cint, flt, now_datetime

from cloudy_core.storage import layout, workers
from cloudy_core.timeutil import to_system

IMAGE_TYPES = re.compile(r"^image/(jpeg|png|gif|webp|heic|heif|avif|tiff|bmp)$")
VIDEO_TYPES = re.compile(
	r"^video/(mp4|quicktime|webm|x-matroska|3gpp|x-m4v|x-msvideo|x-ms-wmv|x-ms-asf|mpeg)$"
)
VARIANTS = ("thumb", "preview", "play", "doc", "motion", "tile")
# Office documents (Drive) get a PDF rendition from the office worker (LibreOffice, isolated).
DOCUMENT_TYPES = {
	"application/vnd.openxmlformats-officedocument.wordprocessingml.document",
	"application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
	"application/vnd.openxmlformats-officedocument.presentationml.presentation",
	"application/vnd.oasis.opendocument.text",
	"application/vnd.oasis.opendocument.spreadsheet",
	"application/vnd.oasis.opendocument.presentation",
	"application/msword",
	"application/vnd.ms-excel",
	"application/vnd.ms-powerpoint",
	"application/rtf",
	"text/rtf",
}
MAX_DOCUMENT_BYTES = 100 << 20
MAX_ATTEMPTS = 3
LEASE_MINUTES = 10
# Videos browsers cannot play get a converted copy (H.264/AAC, 1280 px) when they are at most this long;
# conversion runs after all pending thumbnails, one job at a time. Four hours covers DVD titles (VOB) and
# long phone recordings (D-168); the disk guard and the job timeout (10 min + 4x the length) still apply.
MAX_PLAY_SECONDS = 4 * 3600
# Derived links stay identical for a whole bucket, so browsers can cache thumbnails across page
# loads; a link is valid for one to two buckets and re-authorised on every request (see derived_link).
LINK_BUCKET = 6 * 3600
DERIVED_PATH = "/transfer/derived/"
_JTI_NS = uuid.UUID("6f1c8a3e-58b5-4c43-9a43-4f0f1d2b7e11")


def kind_of(content_type: str | None) -> str | None:
	ct = (content_type or "").lower()
	if IMAGE_TYPES.match(ct):
		return "image"
	if VIDEO_TYPES.match(ct):
		return "video"
	if ct in DOCUMENT_TYPES:
		return "document"
	return None


def ensure_item(blob: str, object_key: str, content_type: str | None) -> None:
	"""Queue processing for a photo or video Blob (once per Blob, whichever app stored it first)."""
	kind = kind_of(content_type)
	if not kind or frappe.db.exists("Cloudy Media Item", blob):
		return
	frappe.get_doc(
		{
			"doctype": "Cloudy Media Item",
			"name": blob,
			"object_key": object_key,
			"kind": kind,
			"content_type": content_type,
			"state": "pending",
			"attempts": 0,
		}
	).db_insert()


def deprioritise(blob: str) -> None:
	"""Bulk work (library imports) waits behind interactive uploads."""
	frappe.db.set_value("Cloudy Media Item", blob, "priority", 1, update_modified=False)


def item(blob: str) -> dict | None:
	return frappe.db.get_value("Cloudy Media Item", blob, "*", as_dict=True)


# --- worker protocol (internal routes) -------------------------------------------------------------------


PLAY_WHERE = """b.state = 'committed' and m.state = 'ready' and m.play_attempts < %(max)s
	and (m.playback = 'pending' or (m.playback = 'processing' and m.play_leased_until < %(now)s))"""
# Hover previews (motion.mp4: the first seconds, small and silent) share the conversion lane. They take a
# few seconds each, so they go before conversions of the same or lower priority.
MOTION_WHERE = """b.state = 'committed' and m.state = 'ready' and m.kind = 'video' and m.motion_attempts < %(max)s
	and (m.motion = 'pending' or (m.motion = 'processing' and m.motion_leased_until < %(now)s))"""
MOTION_SECONDS = 10
MOTION_LEASE_MINUTES = 10
# Workers of contract 8 and later extend their conversion leases while ffmpeg progresses (D-170): a short
# lease, so the job of a worker that died runs again soon.
HEARTBEAT_CONTRACT = 8
HEARTBEAT_LEASE_MINUTES = 15


def claim(
	limit: int, worker: str, lane: str = "", contract: int = 0, tasks=None, version: str = ""
) -> list[dict]:
	"""Lease up to `limit` jobs: pending items or ones whose lease ran out (a crashed worker).
	A worker with two lanes asks for `derive` (thumbnails) and `play` (conversions) separately, so a long
	conversion never holds up new thumbnails; without a lane, conversions come only when no item waits
	for its thumbnails. Only tasks the worker declares under a compatible contract are handed out
	(storage/workers.py): an outdated worker gets nothing."""
	allowed = workers.check_in("media", worker, contract, tasks, version, lane)
	if not allowed:
		return []
	heartbeat = cint(contract) >= HEARTBEAT_CONTRACT
	return [
		{**j, "contract": workers.task_contract("media", j["task"])}
		for j in _claim(limit, lane, allowed, heartbeat)
	]


def _claim(limit: int, lane: str, allowed: set[str], heartbeat: bool = False) -> list[dict]:
	now = now_datetime()
	if lane == "play":
		return _claim_play(now, allowed, heartbeat)
	if lane == "doc":
		jobs = _claim_documents(now) if "doc" in allowed else []
		if not jobs and allowed & {"doctext", "docpages"}:  # PDFs read for apps (D-182, D-194)
			from cloudy_core.storage import doctext

			jobs = doctext.claim(now, allowed & {"doctext", "docpages"})
		return jobs
	if "derive" not in allowed:
		return _claim_idle(now, allowed) if lane == "derive" else []
	limit = max(1, min(cint(limit), 20))
	# Interactive work of either kind goes before bulk work (priority), thumbnails before conversions.
	play_priority = (
		frappe.db.sql(
			f"""select min(m.priority) from `tabCloudy Media Item` m join `tabCloudy Blob` b on b.name = m.name
		where {PLAY_WHERE}""",
			{"max": MAX_ATTEMPTS, "now": now},
		)[0][0]
		if lane != "derive" and "play" in allowed
		else None
	)
	rows = frappe.db.sql(
		"""select m.name, m.object_key, b.storage_path, m.kind, m.content_type, b.size
		from `tabCloudy Media Item` m join `tabCloudy Blob` b on b.name = m.name
		where b.state = 'committed' and m.attempts < %(max)s and m.priority <= %(cap)s and m.kind <> 'document'
			and (m.state = 'pending' or (m.state = 'processing' and m.leased_until < %(now)s))
		order by m.priority, m.creation limit %(limit)s for update skip locked""",
		{
			"max": MAX_ATTEMPTS,
			"now": now,
			"limit": limit,
			"cap": 1 << 30 if play_priority is None else play_priority,
		},
		as_dict=True,
	)
	leased = add_to_date(now, minutes=LEASE_MINUTES)
	for r in rows:
		frappe.db.sql(
			"""update `tabCloudy Media Item` set state = 'processing', leased_until = %s,
			attempts = attempts + 1, modified = %s where name = %s""",
			(leased, now, r.name),
		)
	jobs = [
		{
			"job": r.name,
			"task": "derive",
			"object_key": r.object_key,
			"object_path": layout.effective(r.object_key, r.storage_path),
			"kind": r.kind,
			"content_type": r.content_type,
			"size": cint(r.size),
		}
		for r in rows
	]
	if jobs:
		return jobs
	if lane == "derive":
		return _claim_idle(now, allowed)
	return _claim_play(now, allowed, heartbeat)


def _claim_idle(now, allowed: set[str]) -> list[dict]:
	"""An idle thumbnail lane makes hover previews (seconds each, so they never wait behind a long
	conversion in the other lane), then reads full metadata, the least urgent work."""
	# Gallery tiles first: until a photo has one, the gallery shows its square thumbnail.
	jobs = _claim_tile(now) if "tile" in allowed else []
	if not jobs and "motion" in allowed:
		jobs = _claim_motion(now)
	if not jobs and "meta" in allowed:
		jobs = _claim_meta(now)
	if not jobs and "looks" in allowed:  # where videos come from (D-217)
		from cloudy_core.storage import doctext

		jobs = doctext.claim(now, {"looks"})
	if not jobs and "recolour" in allowed:  # last: a one-off refresh of older previews (D-181)
		jobs = _claim_recolour(now)
	return jobs


TILE_WHERE = """b.state = 'committed' and m.state = 'ready' and m.kind in ('image', 'video')
	and find_in_set('preview', m.variants) and m.tile_attempts < %(max)s
	and (m.tile = 'pending' or (m.tile = 'processing' and m.tile_leased_until < %(now)s))"""


def _claim_tile(now) -> list[dict]:
	rows = frappe.db.sql(
		f"""select m.name, m.object_key, b.storage_path, m.kind, m.content_type, b.size
		from `tabCloudy Media Item` m join `tabCloudy Blob` b on b.name = m.name
		where {TILE_WHERE}
		order by m.priority, m.creation desc limit 1 for update skip locked""",
		{"max": MAX_ATTEMPTS, "now": now},
		as_dict=True,
	)
	for r in rows:
		frappe.db.sql(
			"""update `tabCloudy Media Item` set tile = 'processing', tile_leased_until = %s,
			tile_attempts = tile_attempts + 1 where name = %s""",
			(add_to_date(now, minutes=META_LEASE_MINUTES), r.name),
		)
	return [
		{
			"job": r.name,
			"task": "tile",
			"object_key": r.object_key,
			"object_path": layout.effective(r.object_key, r.storage_path),
			"kind": r.kind,
			"content_type": r.content_type,
			"size": cint(r.size),
		}
		for r in rows
	]


# Refresh of previews made before contract 10 (D-181): the tile column carries it ("recolour" waiting,
# "recolouring" leased), so the photo stays "ready" with its links meanwhile and nothing is analysed again.
RECOLOUR_WHERE = """b.state = 'committed' and m.state = 'ready' and m.kind = 'image' and m.tile_attempts < %(max)s
	and (m.tile = 'recolour' or (m.tile = 'recolouring' and m.tile_leased_until < %(now)s))"""
RECOLOUR_LEASE_MINUTES = 5


def _claim_recolour(now) -> list[dict]:
	rows = frappe.db.sql(
		f"""select m.name, m.object_key, b.storage_path, m.kind, m.content_type, b.size
		from `tabCloudy Media Item` m join `tabCloudy Blob` b on b.name = m.name
		where {RECOLOUR_WHERE}
		order by m.creation desc limit 1 for update skip locked""",
		{"max": MAX_ATTEMPTS, "now": now},
		as_dict=True,
	)
	for r in rows:
		frappe.db.sql(
			"""update `tabCloudy Media Item` set tile = 'recolouring', tile_leased_until = %s,
			tile_attempts = tile_attempts + 1 where name = %s""",
			(add_to_date(now, minutes=RECOLOUR_LEASE_MINUTES), r.name),
		)
	return [
		{
			"job": r.name,
			"task": "recolour",
			"object_key": r.object_key,
			"object_path": layout.effective(r.object_key, r.storage_path),
			"kind": r.kind,
			"content_type": r.content_type,
			"size": cint(r.size),
		}
		for r in rows
	]


# sRGB under the names cameras, phones and editors give it: those previews were already right.
SRGB_NAMES = (
	"sRGB",
	"sRGB IEC61966-2.1",
	"sRGB IEC61966-2-1 black scaled",
	"sRGB built-in",
	"sRGB v4 ICC preference perceptual intent beta",
	"IEC 61966-2-1 Default RGB Colour Space - sRGB",
)
RECOLOUR_CANDIDATES = """kind = 'image' and state = 'ready' and coalesce(tile, '') in ('', 'ready', 'failed')
	and coalesce(json_unquote(json_extract(nullif(exif, ''), '$.color_profile')), '') not in %(srgb)s
	and (%(before)s is null or modified < %(before)s)"""


def queue_recolour(
	before: str | None = None, limit: int = 1_000_000, dry_run: bool = True, items: list[str] | None = None
) -> dict:
	"""Photos whose stored colour profile is not sRGB and whose previews predate contract 10 (`before`: when
	contract-10 workers started; items processed later are already right). With dry_run (the default), only
	counts. `items` limits it to those media items (a rehearsal on a few photos). Each queued photo is read
	once by an idle thumbnail lane; nothing is analysed again."""
	args = {"before": before or None, "srgb": ("", *SRGB_NAMES), "items": tuple(items or ()) or ("",)}
	where = RECOLOUR_CANDIDATES + (" and name in %(items)s" if items else "")
	count = cint(frappe.db.sql(f"select count(*) from `tabCloudy Media Item` where {where}", args)[0][0])
	profiles = frappe.db.sql(
		f"""select json_unquote(json_extract(exif, '$.color_profile')) p, count(*) n from `tabCloudy Media Item`
		where {where} group by p order by n desc limit 10""",
		args,
	)
	queued = 0
	if not dry_run:
		frappe.db.sql(
			f"""update `tabCloudy Media Item` set tile = 'recolour', tile_attempts = 0, tile_leased_until = null
			where {where} limit %(limit)s""",
			{**args, "limit": cint(limit)},
		)
		queued = min(count, cint(limit))
	waiting = cint(
		frappe.db.sql(
			"select count(*) from `tabCloudy Media Item` where tile in ('recolour', 'recolouring')"
		)[0][0]
	)
	return {
		"candidates": count,
		"queued": queued,
		"waiting": waiting,
		"profiles": [list(r) for r in profiles],
	}


def recolour_done(job: str, placeholder: str | None = None) -> None:
	row = frappe.db.sql("select tile from `tabCloudy Media Item` where name = %s for update", job)
	if not row or row[0][0] != "recolouring":
		return
	values = {"tile": "ready", "tile_leased_until": None}
	if placeholder:
		values["thumbhash"] = placeholder
	frappe.db.set_value("Cloudy Media Item", job, values, update_modified=False)
	# No media-ready notification: the same picture, so apps must not analyse it again.


def tile_done(job: str, placeholder: str | None = None) -> None:
	row = frappe.db.sql(
		"select tile, variants from `tabCloudy Media Item` where name = %s for update", job, as_dict=True
	)
	if not row or row[0].tile != "processing":
		return
	variants = [v for v in (row[0].variants or "").split(",") if v in VARIANTS and v != "tile"]
	values = {"tile": "ready", "tile_leased_until": None, "variants": ",".join([*variants, "tile"])}
	if placeholder:
		values["thumbhash"] = placeholder
	frappe.db.set_value("Cloudy Media Item", job, values, update_modified=False)
	# No media-ready notification: the picture did not change, so apps must not analyse it again.


def queue_tiles(limit: int = 1_000_000) -> int:
	"""Gallery tiles for processed photos and videos that have none yet (after an upgrade)."""
	where = "kind in ('image', 'video') and state = 'ready' and (tile is null or tile = '')"
	count = cint(frappe.db.sql(f"select count(*) from `tabCloudy Media Item` where {where}")[0][0])
	frappe.db.sql(
		f"update `tabCloudy Media Item` set tile = 'pending', tile_attempts = 0 where {where} limit %s",
		cint(limit),
	)
	return min(count, cint(limit))


def queue_placeholders(limit: int = 1_000_000) -> int:
	"""ThumbHash placeholders for items whose tile was made before the worker returned them: the tile task
	runs again, reuses the existing tile (it reads only that small image) and returns the placeholder. Tile
	jobs are claimed only when no new upload waits for its thumbnails, and nothing is analysed again."""
	where = "kind in ('image', 'video') and state = 'ready' and tile = 'ready' and (thumbhash is null or thumbhash = '')"
	count = cint(frappe.db.sql(f"select count(*) from `tabCloudy Media Item` where {where}")[0][0])
	frappe.db.sql(
		f"update `tabCloudy Media Item` set tile = 'pending', tile_attempts = 0 where {where} limit %s",
		cint(limit),
	)
	return min(count, cint(limit))


META_WHERE = """b.state = 'committed' and m.state = 'ready' and m.kind in ('image', 'video')
	and m.meta_attempts < %(max)s
	and (m.meta = 'pending' or (m.meta = 'processing' and m.meta_leased_until < %(now)s))"""
META_LEASE_MINUTES = 5
# What Core keeps of a "meta" report (the worker's metaKeys and ParseProbe): anything else is dropped.
META_KEYS = frozenset(
	"""make model lens f_number exposure iso focal_length focal_length_35mm flash software history_software
	creator_tool create_date modify_date date_original offset color_space color_profile bit_depth jpeg_quality
	rating description orientation file_type mime_type altitude compression live_id container bit_rate
	video_codec video_profile pixel_format video_width video_height frame_rate video_bit_rate audio_codec
	audio_channels signals video_marks encoder""".split()
)


def _claim_meta(now) -> list[dict]:
	rows = frappe.db.sql(
		f"""select m.name, m.object_key, b.storage_path, m.kind, m.content_type, b.size
		from `tabCloudy Media Item` m join `tabCloudy Blob` b on b.name = m.name
		where {META_WHERE}
		order by m.priority, m.creation desc limit 1 for update skip locked""",
		{"max": MAX_ATTEMPTS, "now": now},
		as_dict=True,
	)
	for r in rows:
		frappe.db.sql(
			"""update `tabCloudy Media Item` set meta = 'processing', meta_leased_until = %s,
			meta_attempts = meta_attempts + 1 where name = %s""",
			(add_to_date(now, minutes=META_LEASE_MINUTES), r.name),
		)
	return [
		{
			"job": r.name,
			"task": "meta",
			"object_key": r.object_key,
			"object_path": layout.effective(r.object_key, r.storage_path),
			"kind": r.kind,
			"content_type": r.content_type,
			"size": cint(r.size),
		}
		for r in rows
	]


def clean_meta(meta: dict) -> dict:
	out = {}
	for key, value in (meta or {}).items():
		if key not in META_KEYS or isinstance(value, bool):
			continue
		if isinstance(value, int | float):
			if math.isfinite(value):
				out[key] = value
		elif isinstance(value, str) and value.strip():
			out[key] = value.strip()[:200]
	return out


def meta_done(job: str, meta: dict) -> None:
	row = frappe.db.sql(
		"select meta from `tabCloudy Media Item` where name = %s for update", job, as_dict=True
	)
	if not row or row[0].meta != "processing":
		return
	frappe.db.set_value(
		"Cloudy Media Item",
		job,
		{
			"meta": "ready",
			"meta_leased_until": None,
			"exif": json.dumps(clean_meta(meta), separators=(",", ":"), sort_keys=True),
		},
		update_modified=False,
	)


def queue_meta(limit: int = 1_000_000) -> int:
	"""Full metadata for processed photos and videos that have none yet (after an upgrade)."""
	where = "kind in ('image', 'video') and state = 'ready' and (meta is null or meta = '')"
	count = cint(frappe.db.sql(f"select count(*) from `tabCloudy Media Item` where {where}")[0][0])
	frappe.db.sql(
		f"update `tabCloudy Media Item` set meta = 'pending', meta_attempts = 0 where {where} limit %s",
		cint(limit),
	)
	return min(count, cint(limit))


def queue_video_signals(limit: int = 1_000_000) -> int:
	"""Read again the metadata of videos read before contract 9, which lack source marks (container headers
	only: a few milliseconds per video). Idempotent: videos already read with signals are left alone."""
	where = """kind = 'video' and state = 'ready' and meta in ('ready', 'failed')
		and (exif is null or exif not like '%%"signals":%%')"""
	count = cint(frappe.db.sql(f"select count(*) from `tabCloudy Media Item` where {where}")[0][0])
	frappe.db.sql(
		f"update `tabCloudy Media Item` set meta = 'pending', meta_attempts = 0 where {where} limit %s",
		cint(limit),
	)
	return min(count, cint(limit))


def _claim_documents(now) -> list[dict]:
	rows = frappe.db.sql(
		"""select m.name, m.object_key, b.storage_path, m.content_type, b.size
		from `tabCloudy Media Item` m join `tabCloudy Blob` b on b.name = m.name
		where b.state = 'committed' and m.kind = 'document' and m.attempts < %(max)s
			and (m.state = 'pending' or (m.state = 'processing' and m.leased_until < %(now)s))
		order by m.priority, m.creation limit 1 for update skip locked""",
		{"max": MAX_ATTEMPTS, "now": now},
		as_dict=True,
	)
	for r in rows:
		frappe.db.sql(
			"""update `tabCloudy Media Item` set state = 'processing', leased_until = %s,
			attempts = attempts + 1, modified = %s where name = %s""",
			(add_to_date(now, minutes=LEASE_MINUTES), now, r.name),
		)
	return [
		{
			"job": r.name,
			"task": "doc",
			"object_key": r.object_key,
			"object_path": layout.effective(r.object_key, r.storage_path),
			"kind": "document",
			"content_type": r.content_type,
			"size": cint(r.size),
		}
		for r in rows
	]


def doc_done(job: str) -> None:
	row = frappe.db.sql(
		"select state from `tabCloudy Media Item` where name = %s for update", job, as_dict=True
	)
	if row and row[0].state == "processing":
		frappe.db.set_value(
			"Cloudy Media Item",
			job,
			{
				"state": "ready",
				"leased_until": None,
				"variants": "doc",
				"error": None,
				"processed_at": now_datetime(),
			},
		)


def _min_priority(where: str, now):
	return frappe.db.sql(
		f"""select min(m.priority) from `tabCloudy Media Item` m join `tabCloudy Blob` b on b.name = m.name
		where {where}""",
		{"max": MAX_ATTEMPTS, "now": now},
	)[0][0]


def _claim_motion(now) -> list[dict]:
	rows = frappe.db.sql(
		f"""select m.name, m.object_key, b.storage_path, m.content_type, m.duration, b.size
		from `tabCloudy Media Item` m join `tabCloudy Blob` b on b.name = m.name
		where {MOTION_WHERE}
		order by m.priority, m.creation desc limit 1 for update skip locked""",
		{"max": MAX_ATTEMPTS, "now": now},
		as_dict=True,
	)
	for r in rows:
		frappe.db.sql(
			"""update `tabCloudy Media Item` set motion = 'processing', motion_leased_until = %s,
			motion_attempts = motion_attempts + 1, modified = %s where name = %s""",
			(add_to_date(now, minutes=MOTION_LEASE_MINUTES), now, r.name),
		)
	return [
		{
			"job": r.name,
			"task": "motion",
			"object_key": r.object_key,
			"object_path": layout.effective(r.object_key, r.storage_path),
			"kind": "video",
			"content_type": r.content_type,
			"size": cint(r.size),
			"duration": min(flt(r.duration), MOTION_SECONDS),
		}
		for r in rows
	]


def _claim_play(now, allowed: set[str], heartbeat: bool = False) -> list[dict]:
	"""The conversion lane: hover previews and playback copies, more urgent work first; at equal
	priority they take turns, so neither waits for the whole backlog of the other."""
	motion = _min_priority(MOTION_WHERE, now) if "motion" in allowed else None
	if "play" not in allowed:
		return _claim_motion(now) if motion is not None else []
	if motion is not None:
		play = _min_priority(PLAY_WHERE, now)
		turn = cint(frappe.cache.incr("cloudy:media:conversion-turn")) % 2 == 0
		if play is None or cint(motion) < cint(play) or (cint(motion) == cint(play) and turn):
			jobs = _claim_motion(now)
			if jobs:
				return jobs
	rows = frappe.db.sql(
		f"""select m.name, m.object_key, b.storage_path, m.content_type, m.duration, b.size
		from `tabCloudy Media Item` m join `tabCloudy Blob` b on b.name = m.name
		where {PLAY_WHERE}
		order by m.priority, m.creation limit 1 for update skip locked""",
		{"max": MAX_ATTEMPTS, "now": now},
		as_dict=True,
	)
	for r in rows:
		frappe.db.sql(
			"""update `tabCloudy Media Item` set playback = 'processing', play_leased_until = %s,
			play_attempts = play_attempts + 1, modified = %s where name = %s""",
			(
				add_to_date(
					now,
					minutes=HEARTBEAT_LEASE_MINUTES if heartbeat else play_lease_minutes(flt(r.duration)),
				),
				now,
				r.name,
			),
		)
	return [
		{
			"job": r.name,
			"task": "play",
			"object_key": r.object_key,
			"object_path": layout.effective(r.object_key, r.storage_path),
			"kind": "video",
			"content_type": r.content_type,
			"size": cint(r.size),
			"duration": flt(r.duration),
		}
		for r in rows
	]


def extend(job: str, task: str) -> bool:
	"""A worker's conversion is progressing: its lease runs HEARTBEAT_LEASE_MINUTES from now. Only a job
	still processing is extended (one released, finished or taken over meanwhile is left alone)."""
	cols = {"play": RELEASE_COLUMNS["play"], "motion": RELEASE_COLUMNS["motion"]}.get(task)
	if not cols:
		return False
	state, _attempts, lease = cols
	now = now_datetime()
	frappe.db.sql(
		f"""update `tabCloudy Media Item` set `{lease}` = %s where name = %s and `{state}` = 'processing'
		and `{lease}` >= %s""",
		(add_to_date(now, minutes=HEARTBEAT_LEASE_MINUTES), job, now),
	)
	return bool(
		frappe.db.sql(
			f"select 1 from `tabCloudy Media Item` where name = %s and `{state}` = 'processing' and `{lease}` > %s",
			(job, now),
		)
	)


def play_lease_minutes(duration: float) -> int:
	"""Contract-7 workers: their fixed conversion timeout (10 min + 4x the duration) plus a margin."""
	return 15 + math.ceil(4 * max(0.0, duration) / 60)


def play_done(job: str) -> None:
	row = frappe.db.sql(
		"select playback, variants from `tabCloudy Media Item` where name = %s for update", job, as_dict=True
	)
	if not row or row[0].playback != "processing":
		return
	variants = [v for v in (row[0].variants or "").split(",") if v in VARIANTS and v != "play"]
	frappe.db.set_value(
		"Cloudy Media Item",
		job,
		{
			"playback": "ready",
			"play_leased_until": None,
			"error": None,
			"variants": ",".join([*variants, "play"]),
		},
	)


def motion_done(job: str) -> None:
	row = frappe.db.sql(
		"select motion, variants from `tabCloudy Media Item` where name = %s for update", job, as_dict=True
	)
	if not row or row[0].motion != "processing":
		return
	variants = [v for v in (row[0].variants or "").split(",") if v in VARIANTS and v != "motion"]
	frappe.db.set_value(
		"Cloudy Media Item",
		job,
		{"motion": "ready", "motion_leased_until": None, "variants": ",".join([*variants, "motion"])},
	)


def queue_motion(limit: int = 100_000) -> int:
	"""Hover previews for processed videos that have none yet (existing libraries, after an upgrade)."""
	where = "kind = 'video' and state = 'ready' and (motion is null or motion = '')"
	count = cint(frappe.db.sql(f"select count(*) from `tabCloudy Media Item` where {where}")[0][0])
	frappe.db.sql(
		f"update `tabCloudy Media Item` set motion = 'pending', motion_attempts = 0 where {where} limit %s",
		cint(limit),
	)
	return min(count, cint(limit))


def _clip(value, length: int) -> str | None:
	value = str(value or "").strip()
	return value[:length] or None


def done(job: str, result: dict) -> None:
	row = frappe.db.sql(
		"select name, state, kind, variants, playback, motion from `tabCloudy Media Item` where name = %s for update",
		job,
		as_dict=True,
	)
	if not row or row[0].state != "processing":
		return  # lease lost and handed to another worker, or the Blob is gone: ignore the late result
	item = row[0]
	# The worker replaces only thumb and preview; playback copies and hover previews made from the same
	# (immutable) original stay valid.
	kept = [v for v in (item.variants or "").split(",") if v in ("play", "motion", "tile")]
	variants = [v for v in result.get("variants") or [] if v in ("thumb", "preview")]
	lat, lon = result.get("latitude"), result.get("longitude")
	geo = lat is not None and lon is not None and -90 <= flt(lat) <= 90 and -180 <= flt(lon) <= 180
	phash = result.get("phash") or ""
	values = {
		"state": "ready",
		"leased_until": None,
		"error": None,
		"width": max(0, cint(result.get("width"))),
		"height": max(0, cint(result.get("height"))),
		"duration": max(0.0, flt(result.get("duration")))
		if math.isfinite(flt(result.get("duration")))
		else 0,
		"taken_at": _taken_at(result.get("taken_at")),
		"taken_offset": result.get("taken_offset")
		if re.fullmatch(r"[+-]\d\d:\d\d", result.get("taken_offset") or "")
		else None,
		"camera_make": _clip(result.get("camera_make"), 80),
		"camera_model": _clip(result.get("camera_model"), 80),
		"lens_model": _clip(result.get("lens_model"), 120),
		# Float columns are NOT NULL in Frappe: 0, 0 means "no location" (the worker drops a real 0, 0 fix).
		"latitude": flt(lat) if geo else 0,
		"longitude": flt(lon) if geo else 0,
		"phash": phash if re.fullmatch(r"[0-9a-f]{16}", phash) else None,
		"processed_at": now_datetime(),
	}
	if item.kind == "video":
		if item.motion != "ready" or "motion" not in kept:
			values.update(motion="pending", motion_attempts=0, motion_leased_until=None)
			kept = [v for v in kept if v != "motion"]
		if result.get("playable", True):
			values["playback"] = "original"
			kept = [v for v in kept if v != "play"]
		elif not (item.playback == "ready" and "play" in kept):
			values["playback"] = "pending" if values["duration"] <= MAX_PLAY_SECONDS else "skipped"
			kept = [v for v in kept if v != "play"]
	else:
		kept = [v for v in kept if v == "tile"]
	values["variants"] = ",".join([*variants, *kept])
	values["place_checked"] = 0
	if item.kind in ("image", "video"):
		# New previews: the tile and the full metadata are made again (the old tile is shown meanwhile).
		values.update(meta="pending", meta_attempts=0, meta_leased_until=None)
		values.update(tile="pending", tile_attempts=0, tile_leased_until=None)
	frappe.db.set_value("Cloudy Media Item", job, values)
	_notify(job)
	if geo:
		from cloudy_core.storage import places

		places.schedule()


RELEASE_COLUMNS = {
	"tile": ("tile", "tile_attempts", "tile_leased_until"),
	"meta": ("meta", "meta_attempts", "meta_leased_until"),
	"derive": ("state", "attempts", "leased_until"),
	"doc": ("state", "attempts", "leased_until"),
	"play": ("playback", "play_attempts", "play_leased_until"),
	"motion": ("motion", "motion_attempts", "motion_leased_until"),
}


def release(job: str, task: str, worker: str = "", lane: str = "") -> None:
	"""A worker gave a job back unprocessed (it does not implement the task or its contract): the job
	waits for a compatible worker, and the attempt it was charged is returned. Nothing was written."""
	workers.refused("media", worker, lane, task)
	if task in ("doctext", "docpages", "looks"):
		from cloudy_core.storage import doctext

		doctext.release(job)
		return
	if task == "recolour":
		frappe.db.sql(
			"""update `tabCloudy Media Item` set tile = 'recolour', tile_attempts = greatest(tile_attempts - 1, 0),
			tile_leased_until = null where name = %s and tile = 'recolouring'""",
			job,
		)
		return
	cols = RELEASE_COLUMNS.get(task)
	if not cols:
		return
	state, attempts, lease = cols
	frappe.db.sql(
		f"""update `tabCloudy Media Item` set `{state}` = 'pending', `{attempts}` = greatest(`{attempts}` - 1, 0),
		`{lease}` = null where name = %s and `{state}` = 'processing'""",
		job,
	)


def failed(job: str, error: str, permanent: bool, task: str = "derive") -> None:
	if task in ("doctext", "docpages", "looks"):
		from cloudy_core.storage import doctext

		doctext.failed(job, permanent)
		return
	if task == "recolour":  # the earlier previews stay; after the last attempt the photo is left as it was
		row = frappe.db.sql(
			"select tile, tile_attempts from `tabCloudy Media Item` where name = %s for update",
			job,
			as_dict=True,
		)
		if row and row[0].tile == "recolouring":
			final = permanent or cint(row[0].tile_attempts) >= MAX_ATTEMPTS
			frappe.db.set_value(
				"Cloudy Media Item",
				job,
				{"tile": "ready" if final else "recolour", "tile_leased_until": None},
				update_modified=False,
			)
		return
	if task == "tile":
		row = frappe.db.sql(
			"select tile, tile_attempts from `tabCloudy Media Item` where name = %s for update",
			job,
			as_dict=True,
		)
		if row and row[0].tile == "processing":
			final = permanent or cint(row[0].tile_attempts) >= MAX_ATTEMPTS
			frappe.db.set_value(
				"Cloudy Media Item",
				job,
				{"tile": "failed" if final else "pending", "tile_leased_until": None},
				update_modified=False,
			)
		return
	if task == "meta":
		row = frappe.db.sql(
			"select meta, meta_attempts from `tabCloudy Media Item` where name = %s for update",
			job,
			as_dict=True,
		)
		if row and row[0].meta == "processing":
			final = permanent or cint(row[0].meta_attempts) >= MAX_ATTEMPTS
			frappe.db.set_value(
				"Cloudy Media Item",
				job,
				{"meta": "failed" if final else "pending", "meta_leased_until": None},
				update_modified=False,
			)
		return
	if task == "motion":
		row = frappe.db.sql(
			"select motion, motion_attempts from `tabCloudy Media Item` where name = %s for update",
			job,
			as_dict=True,
		)
		if row and row[0].motion == "processing":
			final = permanent or cint(row[0].motion_attempts) >= MAX_ATTEMPTS
			frappe.db.set_value(
				"Cloudy Media Item",
				job,
				{"motion": "failed" if final else "pending", "motion_leased_until": None},
			)
		return
	if task == "play":
		row = frappe.db.sql(
			"select playback, play_attempts from `tabCloudy Media Item` where name = %s for update",
			job,
			as_dict=True,
		)
		if row and row[0].playback == "processing":
			final = permanent or cint(row[0].play_attempts) >= MAX_ATTEMPTS
			frappe.db.set_value(
				"Cloudy Media Item",
				job,
				{
					"playback": "failed" if final else "pending",
					"play_leased_until": None,
					"error": _clip(error, 200),
				},
			)
		return
	row = frappe.db.sql(
		"select name, state, attempts from `tabCloudy Media Item` where name = %s for update",
		job,
		as_dict=True,
	)
	if not row or row[0].state != "processing":
		return
	final = permanent or cint(row[0].attempts) >= MAX_ATTEMPTS
	frappe.db.set_value(
		"Cloudy Media Item",
		job,
		{"state": "failed" if final else "pending", "leased_until": None, "error": _clip(error, 200)},
	)
	if final:
		_notify(job)


def _taken_at(value) -> str | None:
	"""Capture time: ISO 8601 with an offset (converted to site time) or a floating local time."""
	if not value or not isinstance(value, str) or len(value) > 40:
		return None
	try:
		dt = to_system(value)
	except Exception:
		return None
	if not dt or dt.year < 1900 or dt.year > 2200:
		return None
	return dt


def _notify(blob: str) -> None:
	data = item(blob)
	for handler in frappe.get_hooks("cloudy_media_ready"):
		frappe.get_attr(handler)(blob=blob, item=data)


def forget(blobs: list[str]) -> None:
	"""Garbage collection purged these Blobs (transfer removes their derived files)."""
	if blobs:
		frappe.db.delete("Cloudy Media Item", {"name": ["in", blobs]})


# --- derived images --------------------------------------------------------------------------------------


def link_scope() -> tuple:
	"""What this request's links are bound to (device, session epoch, session, share link): computed once
	for a list of items instead of once per link."""
	from cloudy_core.api.storage import link_claim, link_context

	return (*link_context(), link_claim())


def derived_link(user: str, ref: str, object_key: str, variant: str, scope: tuple | None = None) -> str:
	"""A link to one derived image, bound to the reference it shows and to the caller's device,
	session epoch and session: transfer re-checks all of them (like downloads), so deleting,
	unsharing, revoking a device or signing out ends it. Links are identical within a time bucket so
	browsers can reuse cached images. `scope` is this request's `link_scope()`, when already known."""
	from cloudy_core.storage import signing

	device, epoch, session, via = scope or link_scope()
	expires = (int(time.time()) // LINK_BUCKET + 2) * LINK_BUCKET
	claims_id = (
		f"{ref}:{object_key}:{variant}:{user}:{device or ''}:{epoch}:{session}:{expires}:{via.get('ln', '')}"
	)
	token = signing.sign(
		{
			"typ": "derived",
			"jti": str(uuid.uuid5(_JTI_NS, claims_id)),
			"ref": ref,
			"key": object_key,
			"var": variant,
			"sub": user,
			"dev": device or "",
			"ep": cint(epoch),
			"ss": session,
			"exp": expires,
			**via,
		}
	)
	return DERIVED_PATH + token


def links(user: str, media: dict | None, ref: str, scope: tuple | None = None) -> dict:
	"""{"thumb": url, "preview": url, ...} for the variants that exist (empty while processing)."""
	if not media or media.get("state") != "ready" or not media.get("variants"):
		return {}
	scope = scope or link_scope()
	return {
		v: derived_link(user, ref, media["object_key"], v, scope)
		for v in media["variants"].split(",")
		if v in VARIANTS
	}


def links_for_refs(user: str, ref_ids: list[str]) -> dict[str, dict]:
	"""Derived links per Object Ref (for apps that list files, such as Drive)."""
	if not ref_ids:
		return {}
	rows = frappe.db.sql(
		"""select r.name as ref, m.object_key, m.state, m.variants from `tabCloudy Object Ref` r
		join `tabCloudy Media Item` m on m.name = r.`blob` where r.name in %s""",
		(tuple(ref_ids),),
		as_dict=True,
	)
	scope = link_scope()
	return {r.ref: found for r in rows if (found := links(user, r, r.ref, scope))}
