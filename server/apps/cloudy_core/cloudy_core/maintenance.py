"""Scheduled housekeeping."""

from datetime import timedelta

import frappe
from frappe.utils import now_datetime

from cloudy_core.settings import get_settings


def purge_expired_links():
	"""Delete single-use tokens a week after they stopped being usable."""
	cutoff = now_datetime() - timedelta(days=7)
	frappe.db.delete("Cloudy Token", {"expires_at": ["<", cutoff]})
	frappe.db.commit()


def purge_old_audit_events():
	cutoff = now_datetime() - timedelta(days=int(get_settings().audit_retention_days))
	frappe.db.delete("Cloudy Audit Event", {"creation": ["<", cutoff]})
	frappe.db.commit()
