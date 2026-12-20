"""Grouping faces into people, without the database: Core's recognition (faces.py) and the benchmark
(tests/perf/faces_bench.py) run this same code, so what is measured is what runs.

Immich's incremental algorithm (person.service `handleRecognizeFaces`) lets a face join the person of the
nearest face within `max_distance` that has one. With SFace that single link is too weak for a library: on
LFW at Cloudy's former 0.637 it put 846 of 1,000 people seen once into someone else's group and reached a
pairwise precision of 73.6 % (D-172). Here a face joins a person only when

- at least `support` of that person's faces (or all of them, for a smaller person) are within the distance,
  so one look-alike never pulls a face in;
- the best person is ahead of the next one by `margin`, otherwise the face is ambiguous and stays unassigned;
- the user has not taken this face off that person (`blocked`), and the face is not closer to a face the
  user took off that person than to the person's own faces (`negatives`: corrections act as constraints;
  the model itself does not change);
- small faces (`small`) never start a person and join one only within the stricter `small_distance`.

A face with at least `min_faces` faces within the distance (itself included) and no assigned face among them
starts a person (Immich's core faces); others wait until every core face is placed, and never start one.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np

CHUNK = 512


@dataclass
class Rules:
	max_distance: float
	min_faces: int = 3
	support: int = 2
	margin: float = 0.03
	small_distance: float | None = None


@dataclass
class Constraints:
	blocked: dict[int, set[int]] = field(default_factory=dict)  # face -> people the user took it off
	negatives: dict[int, np.ndarray] = field(default_factory=dict)  # person -> faces the user took off it
	small: np.ndarray | None = None  # faces too small to start a person
	no_seed: np.ndarray | None = None  # faces that never start a person (archived photos)


def place(
	emb: np.ndarray,
	person: np.ndarray,
	todo: list[int],
	rules: Rules,
	c: Constraints | None = None,
	progress=None,
) -> list[tuple[int, int, bool]]:
	"""Place the faces `todo` (indices into `emb`, unit rows) in order. `person` holds each face's person
	(-1: none) and is updated; new people get the next free numbers. Returns (face, person, created).
	`progress(done, total)` is called after each chunk (faces looked at, both passes counted)."""
	c = c or Constraints()
	n = len(emb)
	small = c.small if c.small is not None else np.zeros(n, bool)
	no_seed = c.no_seed if c.no_seed is not None else np.zeros(n, bool)
	small_d = rules.small_distance if rules.small_distance is not None else rules.max_distance
	sizes = np.bincount(person[person >= 0]) if (person >= 0).any() else np.zeros(0, int)
	sizes = list(sizes)
	placed: list[tuple[int, int, bool]] = []
	total, seen = len(todo), 0
	for deferred in (False, True):
		if deferred:
			total += len(todo)  # the second pass looks at the deferred faces again
		later = []
		for start in range(0, len(todo), CHUNK):
			part = todo[start : start + CHUNK]
			dist = 1.0 - emb[part] @ emb.T
			for k, i in enumerate(part):
				if person[i] >= 0:
					continue
				d = dist[k]
				d[i] = np.inf
				near = np.flatnonzero(d <= rules.max_distance)
				# The face counts among its own min_faces, as in Immich (its search returns the face itself):
				# a person seen in three photos forms a group (LFW: same precision, D-172 amended).
				core = len(near) + 1 >= rules.min_faces and not small[i] and not no_seed[i]
				if not core and not deferred:
					later.append(i)
					continue
				close = np.flatnonzero(d <= (small_d if small[i] else rules.max_distance))
				owners = person[close]
				blocked = c.blocked.get(i, ())
				best: list[tuple[float, int]] = []
				for p in np.unique(owners[owners >= 0]).tolist():
					if p in blocked:
						continue
					ds = np.sort(d[close[owners == p]])
					need = max(1, min(rules.support, int(sizes[p])))
					if len(ds) < need:
						continue
					dp = float(ds[need - 1])
					neg = c.negatives.get(p)
					if neg is not None and len(neg) and float(d[neg].min()) < dp:
						continue  # more like a face the user said is not this person
					best.append((dp, p))
				best.sort()
				if best:
					if len(best) > 1 and best[1][0] - best[0][0] < rules.margin:
						continue  # ambiguous: left for the user
					p = best[0][1]
					person[i] = p
					sizes[p] += 1
					placed.append((i, p, False))
				elif core and not deferred and not (person[near] >= 0).any():
					p = len(sizes)
					sizes.append(1)
					person[i] = p
					placed.append((i, p, True))
			seen += len(part)
			if progress:
				progress(seen, total)
		todo = later
	return placed


def split(emb: np.ndarray, rules: Rules, c: Constraints | None = None, progress=None) -> np.ndarray:
	"""The groups one person's faces form under `rules` alone (review of an existing person): -1 for faces
	that join none. Groups are numbered by size, largest first."""
	person = np.full(len(emb), -1)
	place(emb, person, list(range(len(emb))), rules, c, progress)
	if not (person >= 0).any():
		return person
	order = np.argsort(-np.bincount(person[person >= 0]), kind="stable")
	rank = np.empty_like(order)
	rank[order] = np.arange(len(order))
	return np.where(person >= 0, rank[np.maximum(person, 0)], -1)
