"""Retry what the media worker could not do before contract 7 (D-168, D-169): playback copies stopped by the
memory limit (4K HEVC, long recordings), videos longer than the old 30-minute playback limit, and pictures
whose thumbnail failed (damaged JPEGs are now decoded with concealment). Only the task's state and attempts
are reset; originals and finished derivatives are untouched. Older workers no longer receive work."""

import frappe

from cloudy_core.storage.media import MAX_PLAY_SECONDS


def execute():
	play = frappe.db.sql(
		"""select count(*) from `tabCloudy Media Item` where playback = 'failed'
		or (playback = 'skipped' and duration <= %s)""",
		MAX_PLAY_SECONDS,
	)[0][0]
	pictures = frappe.db.count("Cloudy Media Item", {"state": "failed", "kind": "image"})
	frappe.db.sql(
		"""update `tabCloudy Media Item` set playback = 'pending', play_attempts = 0, play_leased_until = null,
		error = null where playback = 'failed' or (playback = 'skipped' and duration <= %s)""",
		MAX_PLAY_SECONDS,
	)
	frappe.db.sql(
		"""update `tabCloudy Media Item` set state = 'pending', attempts = 0, leased_until = null, error = null
		where state = 'failed' and kind = 'image'"""
	)
	print(f"cloudy: media retried: {play} playback copies, {pictures} pictures")
