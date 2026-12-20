"""Dry-run report of the garbage collector's backlog: what the next passes would do, without doing it.

Read-only: plain SELECTs, no row locks, no writes, no files touched. Owners are reported as classes
(live account, erased account, synthetic test account) and live accounts as salted pseudonyms, never
as names; no file names, keys or paths are printed. Optionally compares with a list of object keys
found on disk (one key per line, e.g. `find objects -type f -printf '%f\\n'`) to report files whose
bytes are already absent.

    bench --site SITE execute cloudy_core.storage.gc_report.run --kwargs '{"keys_file": "/tmp/keys"}'
"""

from __future__ import annotations

import hashlib
import json
import secrets
from collections import Counter, defaultdict

import frappe
from frappe.utils import add_to_date, cint, get_datetime, now_datetime

TEST_DOMAIN = "@cloudy-test.example"
AGE_BUCKETS = ((1, "<1 d"), (7, "1-7 d"), (30, "7-30 d"), (10**6, ">30 d"))


def _age(value, now) -> str:
	if not value:
		return "unset"
	days = (now - get_datetime(value)).total_seconds() / 86400
	return next(label for limit, label in AGE_BUCKETS if days < limit)


def _owner_class(user: str | None, users: set[str], accounts: set[str]) -> str:
	if not user:
		return "no owner"
	if user.endswith(TEST_DOMAIN):
		return "synthetic (exists)" if user in users else "synthetic (erased)"
	if user in users:
		return "live account" if user in accounts else "live user without account"
	return "erased account"


def collect(keys: set[str] | None = None) -> dict:
	from cloudy_core.settings import get_settings
	from cloudy_core.storage.engine import MEDIA_LEASES

	now = now_datetime()
	settings = get_settings()
	grace = add_to_date(now, hours=-cint(settings.gc_grace_hours))
	retention = add_to_date(now, days=-cint(settings.quarantine_retention_days))
	salt = secrets.token_hex(8)  # pseudonyms are stable within one report only
	users = set(frappe.get_all("User", pluck="name"))
	accounts = set(frappe.get_all("Cloudy Account", pluck="user"))
	leased = " or ".join(f"m.`{c}` > %(now)s" for c in MEDIA_LEASES)
	rows = frappe.db.sql(
		f"""select b.name, b.user, b.state, b.size, b.object_key, b.gc_marked_at, b.released_at,
			b.quarantined_at, b.release_attempts, (b.release_error is not null) as has_error,
			coalesce({leased}, 0) as leased
		from `tabCloudy Blob` b left join `tabCloudy Media Item` m on m.name = b.name
		where b.state in ('gc_candidate', 'releasing', 'quarantining', 'quarantined')""",
		{"now": now},
		as_dict=True,
	)
	names = [r.name for r in rows]
	refs, ref_users, lens = Counter(), defaultdict(set), Counter()
	for chunk in (names[i : i + 1000] for i in range(0, len(names), 1000)):
		for blob, user in frappe.db.sql(
			"select `blob`, user from `tabCloudy Object Ref` where `blob` in %s", (chunk,)
		):
			refs[blob] += 1
			ref_users[blob].add(user)
		for blob, count in frappe.db.sql(
			"select `blob`, count(*) from `tabLens Asset` where `blob` in %s group by `blob`", (chunk,)
		):
			lens[blob] += count

	groups: dict[tuple, dict] = defaultdict(lambda: {"files": 0, "bytes": 0, "ages": Counter()})
	checks = Counter()
	owners = Counter()
	for r in rows:
		owner = _owner_class(r.user, users, accounts)
		if owner == "live account":
			owners[hashlib.sha256((salt + r.user).encode()).hexdigest()[:6]] += 1
		if r.state == "gc_candidate":
			if not r.gc_marked_at:
				action, since = "candidate without mark (never claimed)", None
			elif get_datetime(r.gc_marked_at) > grace:
				action, since = "candidate within grace (waits)", r.gc_marked_at
			elif refs[r.name]:
				action, since = ("candidate with reference (restored to committed)", r.gc_marked_at)
			else:
				action, since = "candidate past grace (quarantine)", r.gc_marked_at
		elif r.state == "releasing":
			since = r.released_at
			if refs[r.name]:
				action = "released with reference (restored)"
			elif r.leased:
				action = "released, media lease active (waits)"
			else:
				action = "released (delete bytes now)"
			if cint(r.release_attempts) or r.has_error:
				checks["released files with earlier failed attempts"] += 1
		elif r.state == "quarantining":
			action, since = "quarantining (claimed, result not reported)", None
		else:
			since = r.quarantined_at
			past = r.quarantined_at and get_datetime(r.quarantined_at) <= retention
			action = "quarantined past retention (purge)" if past else "quarantined within retention (kept)"
		g = groups[(action, owner)]
		g["files"] += 1
		g["bytes"] += cint(r.size)
		g["ages"][_age(since, now)] += 1
		if refs[r.name] and r.user not in ref_users[r.name]:
			checks["referenced by another account than the owner"] += 1
		if lens[r.name]:
			checks["still used by a Lens asset"] += 1
		if keys is not None and r.state in ("gc_candidate", "releasing"):
			checks[
				"bytes present on disk" if r.object_key in keys else "bytes already absent from objects/"
			] += 1

	return {
		"generated_at": now.isoformat(timespec="seconds"),
		"gc_grace_hours": cint(settings.gc_grace_hours),
		"quarantine_retention_days": cint(settings.quarantine_retention_days),
		"groups": [
			{
				"action": a,
				"owner": o,
				"files": g["files"],
				"gb": round(g["bytes"] / 1e9, 3),
				"ages": dict(g["ages"]),
			}
			for (a, o), g in sorted(groups.items())
		],
		"live_account_pseudonyms": dict(owners),
		"checks": dict(checks),
	}


def run(keys_file: str | None = None) -> None:
	keys = None
	if keys_file:
		with open(keys_file) as f:
			keys = {line.strip() for line in f if line.strip()}
	print(json.dumps(collect(keys), indent=1, default=str))
