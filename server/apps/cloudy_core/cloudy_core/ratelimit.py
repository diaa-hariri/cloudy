"""Fixed-window rate limits in Valkey, keyed by a hash of the identifier (never the raw value)."""

from __future__ import annotations

import frappe
from frappe.utils.data import sha256_hash

PREFIX = "cloudy:rl:"


class RateLimited(Exception):
	def __init__(self, retry_after: int):
		super().__init__("rate limited")
		self.retry_after = max(int(retry_after), 1)


def _key(bucket: str, identifier: str) -> bytes:
	return frappe.cache.make_key(f"{PREFIX}{bucket}:{sha256_hash(str(identifier).lower())}")


def hit(bucket: str, identifier: str | None, limit: int, window: int) -> int:
	"""Count one event; raise RateLimited once more than `limit` happened within `window` seconds."""
	if not identifier:
		return 0
	key = _key(bucket, identifier)
	pipe = frappe.cache.pipeline()
	pipe.incr(key)
	pipe.expire(key, window, nx=True)
	pipe.ttl(key)
	count, _, ttl = pipe.execute()
	if count > limit:
		raise RateLimited(ttl if ttl and ttl > 0 else window)
	return count


def count(bucket: str, identifier: str | None) -> tuple[int, int]:
	"""Current (count, seconds until reset) without counting."""
	if not identifier:
		return 0, 0
	key = _key(bucket, identifier)
	pipe = frappe.cache.pipeline()
	pipe.get(key)
	pipe.ttl(key)
	value, ttl = pipe.execute()
	return int(value or 0), max(int(ttl or 0), 0)


def reset(bucket: str, identifier: str | None) -> None:
	if identifier:
		frappe.cache.delete(_key(bucket, identifier))


def reset_all() -> None:
	"""Clear every Cloudy rate limit of this site (tests and operators only)."""
	pattern = frappe.cache.make_key(PREFIX) + b"*"
	keys = list(frappe.cache.scan_iter(match=pattern, count=500))
	if keys:
		frappe.cache.delete(*keys)
