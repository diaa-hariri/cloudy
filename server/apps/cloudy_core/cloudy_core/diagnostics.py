"""Operator diagnostics, run with `bench --site <site> execute cloudy_core.diagnostics.<name>`.

Not whitelisted: these are never reachable over HTTP.
"""

import time

import frappe

PROBE_PREFIX = "cloudy:probe:"


def queue_round_trip(timeout: float = 30.0) -> dict:
	"""Enqueue a job and wait for a worker to run it: proves queue (Valkey), worker and cache together."""
	token = frappe.generate_hash(length=20)
	key = PROBE_PREFIX + token
	started = time.monotonic()
	frappe.enqueue("cloudy_core.diagnostics._write_probe", queue="short", key=key, token=token)
	while time.monotonic() - started < timeout:
		if frappe.cache.get_value(key, use_local_cache=False) == token:
			frappe.cache.delete_value(key)
			elapsed_ms = round((time.monotonic() - started) * 1000)
			print(f"queue round trip ok in {elapsed_ms} ms")
			return {"status": "ok", "elapsed_ms": elapsed_ms}
		time.sleep(0.1)
	raise TimeoutError(f"no worker processed the probe job within {timeout} s")


def _write_probe(key: str, token: str) -> None:
	frappe.cache.set_value(key, token, expires_in_sec=60)
