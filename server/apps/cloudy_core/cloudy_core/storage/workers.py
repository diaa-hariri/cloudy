"""Job contracts between Core and its workers (cloudy-media, cloudy-faces, cloudy-clip).

Every claim carries the worker's contract version and the tasks it implements. Core hands a worker only
tasks it declares and whose contract it meets; a worker below the minimum contract gets no work at all and
is reported as outdated (Administration, `cloudy.sh workers-check`). Each job names its task and contract,
so a worker also refuses what it does not understand (and gives the job back untouched) instead of
guessing. This is what keeps a worker image older than Core from acting on jobs it does not know (D-080).
"""

from __future__ import annotations

import json
import time

import frappe
from frappe.utils import cint

# Bump a family's `contract` when a task is added or a task's meaning changes, and raise `min` when older
# workers must stop working (for example because they would mishandle current jobs).
CONTRACTS: dict[str, dict] = {
	# 3: "meta", the full embedded metadata of an original (duplicate review); 4: "tile", gallery thumbnails in
	# the picture's proportions; 5: "tile" also returns the tile's ThumbHash placeholder. Older workers keep
	# the rest. 6: jobs carry the object's recorded path (library layout, storage review of 2026-12-12) and
	# derived files use the random-tail sharding: older images would read and write the wrong places.
	# 7: bounded memory (decoder threads), ASF durations without preroll, damaged JPEGs decoded with
	# concealment (D-169): older images run 4K conversions out of memory, so they stop working.
	# 8: conversions at most 30 fps with HDR mapped to SDR, on the GPU when there is one, under a progress-aware
	# budget that keeps its lease with internal/media/extend (D-170). Contract-7 workers still convert, with
	# the long fixed lease. 9: "meta" also reports a video's source marks and the signals version (Lens
	# classifier, D-175): only contract-9 workers read metadata, so every video read from now on has them.
	# 10: images with a colour profile keep their colours (Display P3 previews, thumbnails and tiles with their
	# profile) and HDR video posters are mapped to SDR: only contract-10 workers derive and make tiles (D-181).
	# 11: "recolour" makes the preview, thumbnail and tile of a photo again from its original, with its colour
	# profile, for photos processed before contract 10 (D-181); nothing else about the photo changes.
	# 12: "doctext" reads the text layer of a PDF (lines with position and size) for an app, in the office
	# worker's sandbox (scanned document names, D-182). 13: "docpages" renders the pages of a PDF without a text
	# layer as pictures for the OCR worker, in the office worker's sandbox (Smart Scan, D-194). 14: "looks" reports how
	# a video file was written and publishes a few of its frames for the OCR worker (video sources in Lens, D-217).
	"media": {
		"contract": 14,
		"min": 7,
		"tasks": {
			"derive": 10,
			"play": 1,
			"doc": 1,
			"motion": 2,
			"meta": 9,
			"tile": 10,
			"recolour": 11,
			"doctext": 12,
			"docpages": 13,
			"looks": 14,
		},
	},
	# 2: thumbnails for drawn faces ("crop"), and scans keep the thumbnails Core lists (older images pruned them).
	# 3 (faces, clip; ocr 2): derived files use the random-tail sharding (storage review of 2026-12-12).
	# 4: YuNet + SFace (128-number embeddings, D-163); older workers would report embeddings of another model.
	# 5: each face's picture quality, and the "quality" task rating faces found earlier (D-172). Contract-4
	# workers still detect; covers then use detection confidence and size until a newer worker rates them.
	"faces": {"contract": 5, "min": 4, "tasks": {"faces": 1, "crop": 2, "quality": 5}},
	# 2: every embedding comes with the preview's pixel signature (duplicate review needs both).
	"clip": {"contract": 3, "min": 3, "tasks": {"clip": 2}},
	# ocr 3: a Smart Scan job may name a rendered PDF page (`image`, D-194) instead of the item's preview; such
	# jobs go only to contract-3 workers, the rest to every compatible one.
	"ocr": {"contract": 3, "min": 2, "tasks": {"ocr": 1}},
	# What people write in Flow, Basket, Agenda and Tempo (D-216).
	"translate": {"contract": 1, "min": 1, "tasks": {"translate": 1}},
}
REGISTRY = "cloudy:workers"
SEEN_SECONDS = 15 * 60  # a worker not heard from for this long is no longer listed


def task_contract(family: str, task: str) -> int:
	return cint(CONTRACTS[family]["tasks"].get(task))


def check_in(family: str, worker: str, contract, tasks, version: str = "", lane: str = "") -> set[str]:
	"""Record a claiming worker and return the tasks it may be given (empty when it is outdated)."""
	spec = CONTRACTS[family]
	contract = cint(contract)
	declared = {str(t) for t in (tasks or []) if isinstance(t, str)}
	if contract < spec["min"]:
		allowed: set[str] = set()
		status = "outdated"
	else:
		allowed = {t for t, need in spec["tasks"].items() if t in declared and contract >= need}
		status = "newer" if contract > spec["contract"] else "compatible"
	entry = {
		"family": family,
		"worker": (worker or "?")[:64],
		"lane": (lane or "")[:16],
		"version": (version or "")[:32],
		"contract": contract,
		"required": spec["min"],
		"current": spec["contract"],
		"tasks": sorted(declared)[:16],
		"missing": sorted(set(spec["tasks"]) - declared),
		"status": status,
		"seen": int(time.time()),
	}
	key = f"{family}:{entry['worker']}:{entry['lane']}"
	previous = frappe.cache.hget(REGISTRY, key)
	if status == "outdated" and (not previous or previous.get("status") != "outdated"):
		frappe.logger("cloudy").warning(
			f"worker_outdated family={family} worker={entry['worker']} contract={contract} required={spec['min']}"
		)
	entry["unsupported"] = cint((previous or {}).get("unsupported"))
	frappe.cache.hset(REGISTRY, key, entry)
	if allowed and migrating():
		return set()  # a storage migration moves derived directories: no worker writes meanwhile
	return allowed


def migrating() -> bool:
	"""A storage migration holds the object area: claims answer "paused" (not "outdated")."""
	from cloudy_core.storage import holds

	return bool(holds.active("migration"))


def refused(family: str, worker: str, lane: str, task: str) -> None:
	"""A worker gave a job back because it does not implement it: count it for Administration."""
	key = f"{family}:{(worker or '?')[:64]}:{(lane or '')[:16]}"
	entry = frappe.cache.hget(REGISTRY, key) or {"family": family, "worker": worker, "lane": lane}
	entry["unsupported"] = cint(entry.get("unsupported")) + 1
	entry["last_unsupported"] = str(task)[:16]
	frappe.cache.hset(REGISTRY, key, entry)
	frappe.logger("cloudy").warning(f"worker_refused family={family} worker={worker} task={task}")


def listing() -> list[dict]:
	"""Workers heard from recently, with their compatibility."""
	now = int(time.time())
	rows = []
	for key, entry in (frappe.cache.hgetall(REGISTRY) or {}).items():
		if not isinstance(entry, dict) or now - cint(entry.get("seen")) > SEEN_SECONDS:
			frappe.cache.hdel(REGISTRY, key)
			continue
		rows.append({**entry, "age": now - cint(entry.get("seen"))})
	return sorted(rows, key=lambda e: (e.get("family", ""), e.get("worker", ""), e.get("lane", "")))


def readiness() -> dict:
	"""For deployment checks: the contracts Core requires and the workers it has seen."""
	return {
		"contracts": {
			f: {"contract": s["contract"], "min": s["min"], "tasks": sorted(s["tasks"])}
			for f, s in CONTRACTS.items()
		},
		"workers": listing(),
		"time": int(time.time()),
	}


def readiness_json() -> None:
	"""`bench execute cloudy_core.storage.workers.readiness_json` prints readiness() (cloudy.sh)."""
	print(json.dumps(readiness()))
