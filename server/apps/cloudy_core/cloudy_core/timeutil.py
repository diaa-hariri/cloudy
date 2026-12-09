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
