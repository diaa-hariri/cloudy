"""Offline location search: fill Cloudy Place from the GeoNames data already on the server."""

import frappe

from cloudy_core.storage import places


def execute():
	if not frappe.db.count("Cloudy Place"):
		places.load_table()
