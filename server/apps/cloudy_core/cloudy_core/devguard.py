"""Destructive test tooling refuses any site it cannot positively identify as disposable (A6, 2026-12-12).

Test fixtures and clean-up helpers delete accounts, files and records. They run only when the site says
it is a development or test site, by name and configuration, and nothing marks it as protected. Anything
else, an unset value included, is refused: a production server or the public demo (reviewer accounts,
showcase content) can never be emptied by a test run, whatever addresses its accounts use.
"""

from __future__ import annotations

import frappe

DISPOSABLE_ENVIRONMENTS = ("development", "test")
DISPOSABLE_SITE_SUFFIX = ".localhost"


class NotDisposable(Exception):
	pass


def disposable_problem() -> str | None:
	conf = frappe.conf
	site = getattr(frappe.local, "site", "") or ""
	env = conf.get("cloudy_environment")
	if env not in DISPOSABLE_ENVIRONMENTS:
		return f"cloudy_environment is {env!r}, not one of {DISPOSABLE_ENVIRONMENTS}"
	if not site.endswith(DISPOSABLE_SITE_SUFFIX):
		return f"site {site!r} is not a local development site (*{DISPOSABLE_SITE_SUFFIX})"
	if conf.get("cloudy_protected"):
		return "the site is marked cloudy_protected"
	return None


def require_disposable(action: str) -> None:
	"""Call before any destructive test or clean-up step."""
	problem = disposable_problem()
	if problem:
		raise NotDisposable(f"refusing to {action}: {problem}")
