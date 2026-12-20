"""Durable coordination between storage operations (storage review of 2026-12-12, A4).

A hold is a row in `Cloudy Storage Hold`. While one is active the garbage collector hands out no work
and object reconciliation does not run, so a backup, a storage migration or maintenance sees a stable
object area. Holds live in the database, never in the cache: memory pressure cannot drop them. Each
one expires, so a crashed holder blocks the collector at most until its expiry; holders renew a long
operation.

The collector claims work under the MariaDB named lock `GC_CLAIM_LOCK:<database>`. `acquire` commits its row,
then takes and drops that lock (so no claim that missed the row is still running) and waits until the
files handed out before the hold have been moved (no Blob left `quarantining`). Named locks belong to
the database connection: a crashed claim releases its lock with the connection.

Account deletion drops references only; the bytes follow through the collector, so it needs no hold.
"""

from __future__ import annotations

import time
import uuid

import frappe
from frappe.utils import add_to_date, cint, get_datetime, now_datetime

from cloudy_core import audit

CLAIM_TTL_MINUTES = 10  # a collector batch takes seconds; an older unreported claim was abandoned
PURPOSES = ("backup", "migration", "maintenance")
MAX_SECONDS = 7 * 24 * 3600
GC_CLAIM_LOCK = "cloudy_gc_claim"


def _lock_name() -> str:
	"""Named locks are server-wide: each site's database gets its own (sites share a MariaDB server)."""
	return f"{GC_CLAIM_LOCK}:{frappe.conf.db_name}"[:64]


MAINTENANCE_HOLD = "maintenance"  # the administrator's pause (operations API) and pause_gc()


def active(purpose: str | None = None) -> list[dict]:
	filters = [["expires_at", ">", now_datetime()]]
	if purpose:
		filters.append(["purpose", "=", purpose])
	return frappe.get_all(
		"Cloudy Storage Hold",
		filters=filters,
		fields=["name", "purpose", "expires_at", "creation", "note"],
		order_by="expires_at desc",
	)


def active_named(name: str) -> bool:
	return bool(frappe.db.exists("Cloudy Storage Hold", {"name": name, "expires_at": (">", now_datetime())}))


def held_since(started_at) -> bool:
	"""True if a hold is active now or was taken at or after `started_at`: an operation that started
	before a migration began must not act on what it saw (files may have moved meanwhile)."""
	return bool(
		frappe.db.sql(
			"select 1 from `tabCloudy Storage Hold` where expires_at > %s or creation >= %s limit 1",
			(now_datetime(), started_at),
		)
	)


def acquire(purpose: str, seconds: int, name: str | None = None, note: str = "", wait: int = 120) -> dict:
	"""Takes (or renews) a hold and returns {"hold", "expires_at", "settled", "in_flight"}.
	`settled` is False if files handed out before the hold were still moving after `wait` seconds;
	the caller decides whether to go on (a backup must not)."""
	if purpose not in PURPOSES:
		frappe.throw(f"Unknown hold purpose {purpose!r}")
	seconds = max(1, min(cint(seconds), MAX_SECONDS))
	if purpose == "migration":
		other = [h for h in active("migration") if h.name != name]
		if other:
			frappe.throw("Another storage migration holds the object area", exc=frappe.ValidationError)
	expires = add_to_date(now_datetime(), seconds=seconds)
	name = name or str(uuid.uuid4())
	_purge_expired()
	if not active_named(name):  # a new hold, even under a reused name: its creation time matters
		frappe.db.delete("Cloudy Storage Hold", {"name": name})
	if frappe.db.exists("Cloudy Storage Hold", name):
		frappe.db.set_value("Cloudy Storage Hold", name, {"purpose": purpose, "expires_at": expires})
	else:
		frappe.get_doc(
			{"doctype": "Cloudy Storage Hold", "purpose": purpose, "expires_at": expires, "note": note[:140]}
		).insert(ignore_permissions=True, set_name=name)
		audit.record("storage.hold_acquired", subject=name, purpose=purpose, seconds=seconds)
	frappe.db.commit()  # visible to the collector before we wait for it
	settled, in_flight = _settle(wait)
	return {"hold": name, "expires_at": str(expires), "settled": settled, "in_flight": in_flight}


def release(name: str) -> bool:
	"""Ends a hold now. The row stays a day, so scans that started before it still see it (held_since)."""
	if not active_named(name):
		return False
	frappe.db.set_value("Cloudy Storage Hold", name, "expires_at", now_datetime())
	audit.record("storage.hold_released", subject=name)
	frappe.db.commit()
	return True


def _settle(wait: int) -> tuple[bool, int]:
	deadline = time.monotonic() + max(0, wait)
	got = frappe.db.sql("select get_lock(%s, %s)", (_lock_name(), max(1, wait)))[0][0]
	if cint(got):
		frappe.db.sql("select release_lock(%s)", _lock_name())
	while True:
		in_flight = cint(  # an older claim was abandoned (its result never came): nothing is moving
			frappe.db.sql(
				"select count(*) from `tabCloudy Blob` where state = 'quarantining' and modified >= %s",
				add_to_date(now_datetime(), minutes=-CLAIM_TTL_MINUTES),
			)[0][0]
		)
		if cint(got) and not in_flight:
			return True, 0
		if time.monotonic() >= deadline:
			return False, in_flight
		time.sleep(1)
		frappe.db.rollback()  # a fresh snapshot for the next count


def _purge_expired() -> None:
	"""Expired holds stay a day for the record, then go."""
	frappe.db.delete("Cloudy Storage Hold", {"expires_at": ("<", add_to_date(now_datetime(), days=-1))})


def claim_lock() -> bool:
	"""Taken by the collector for one claim; False if another claim is running (it then skips)."""
	return bool(cint(frappe.db.sql("select get_lock(%s, 0)", _lock_name())[0][0]))


def claim_unlock() -> None:
	frappe.db.sql("select release_lock(%s)", _lock_name())


def describe() -> list[dict]:
	return [
		{"purpose": h.purpose, "expires_at": str(get_datetime(h.expires_at)), "note": h.note or ""}
		for h in active()
	]
