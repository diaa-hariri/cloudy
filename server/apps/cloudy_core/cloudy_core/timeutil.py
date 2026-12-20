"""Timestamps at the API boundary.

Frappe stores naive datetimes in the site's system time zone. The API always sends ISO 8601 with an
explicit offset, so clients in any time zone read them correctly, and every timestamp it receives is
converted back to naive system time before it is compared with stored values.
"""

from __future__ import annotations

import datetime as dt
from functools import lru_cache
from zoneinfo import ZoneInfo

from frappe.utils import get_datetime, get_system_timezone


@lru_cache(maxsize=4)
def _zone(name: str) -> ZoneInfo:
	return ZoneInfo(name)


def system_zone() -> ZoneInfo:
	return _zone(get_system_timezone())


def to_iso(value: dt.datetime) -> str:
	"""A stored (naive, system time) or aware datetime as ISO 8601 with its offset."""
	if value.tzinfo is None:
		value = value.replace(tzinfo=system_zone())
	return value.isoformat()


def to_system(value) -> dt.datetime:
	"""Parse a client timestamp; aware values are converted to naive system time. Raises ValueError."""
	parsed = get_datetime(value)
	if parsed is None:
		raise ValueError("empty timestamp")
	if parsed.tzinfo is not None:
		parsed = parsed.astimezone(system_zone()).replace(tzinfo=None)
	return parsed


# --- wall-clock times in a person's zone (Agenda, Tempo; D-190) -------------------------------------------


@lru_cache(maxsize=1)
def _zones() -> frozenset[str]:
	from zoneinfo import available_timezones

	return frozenset(available_timezones())


def valid_zone(name: str) -> ZoneInfo:
	"""An IANA zone ("Europe/Zurich"); ValueError otherwise."""
	if not isinstance(name, str) or name not in _zones():
		raise ValueError(f"unknown time zone {name!r}")
	return _zone(name)


def wall_to_utc(local: dt.datetime, zone: str) -> dt.datetime:
	"""A naive wall-clock time in `zone` as naive UTC. A time that does not exist (the hour skipped when
	clocks go forward) moves forward by the gap; a time that happens twice (clocks go back) is the first."""
	# PEP 495, fold=0: in a gap the offset before the change applies (02:30 reads as 03:30); in a repeated
	# hour, the first occurrence.
	return local.replace(tzinfo=valid_zone(zone), fold=0).astimezone(dt.UTC).replace(tzinfo=None)


def utc_to_wall(utc: dt.datetime, zone: str) -> dt.datetime:
	return utc.replace(tzinfo=dt.UTC).astimezone(valid_zone(zone)).replace(tzinfo=None)
