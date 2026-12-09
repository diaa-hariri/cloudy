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
	# the rest.
	"media": {
		"contract": 5,
		"min": 2,
		"tasks": {"derive": 1, "play": 1, "doc": 1, "motion": 2, "meta": 3, "tile": 5},
	},
	# 2: thumbnails for drawn faces ("crop"), and scans keep the thumbnails Core lists (older images pruned them).
	"faces": {"contract": 2, "min": 2, "tasks": {"faces": 1, "crop": 2}},
	# 2: every embedding comes with the preview's pixel signature (duplicate review needs both).
	"clip": {"contract": 2, "min": 2, "tasks": {"clip": 2}},
	"ocr": {"contract": 1, "min": 1, "tasks": {"ocr": 1}},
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
	return allowed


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
