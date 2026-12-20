"""Place names in the app's languages: fill Cloudy Place Name from the GeoNames data on the server."""

import frappe

from cloudy_core.storage import places


def execute():
	if not frappe.db.count("Cloudy Place Name"):
		places.load_names()
