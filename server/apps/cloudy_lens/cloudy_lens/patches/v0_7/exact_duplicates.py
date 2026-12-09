"""Duplicate detection compares libraries of up to EXACT_LIMIT items exactly (D-146): examine them once more,
so pairs the approximate vector index missed are found. Only duplicate detection runs again (no media,
faces, smart search or text work); dismissed pairs stay dismissed."""

import frappe

from cloudy_lens import clip, dupes


def execute():
	clip.ensure_table()
	for (owner,) in frappe.db.sql(
		f"select owner_user from `{clip.TABLE}` group by owner_user having count(*) <= %s", dupes.EXACT_LIMIT
	):
		dupes.queue(owner)
