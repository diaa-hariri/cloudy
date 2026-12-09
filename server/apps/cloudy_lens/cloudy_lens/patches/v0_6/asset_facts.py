"""Effective place and camera on every asset (D-098), from its media item and location correction."""

import frappe


def execute():
	from cloudy_lens import geo

	frappe.db.sql(
		f"""update {geo.FROM} set a.loc_known = {geo.LOCATED}, a.loc_country = nullif({geo.COUNTRY}, ''),
			a.loc_region = nullif({geo.REGION}, ''), a.loc_name = nullif({geo.NAME}, ''),
			a.cam_make = nullif(m.camera_make, ''), a.cam_model = nullif(m.camera_model, ''),
			a.cam_lens = nullif(m.lens_model, '')"""
	)
	frappe.cache.delete_keys("cloudy:lens:summary:")
	frappe.cache.delete_keys("cloudy:lens:search-options:")
