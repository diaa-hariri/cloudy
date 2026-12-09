"""Milestone 3: sites created before `admin_two_factor_required` existed stored 0 for it (the setting
defaulted to the in-memory zero). Administrators must use 2FA, so turn it on once."""

import frappe


def execute():
	frappe.db.set_single_value("Cloudy Settings", "admin_two_factor_required", 1)
