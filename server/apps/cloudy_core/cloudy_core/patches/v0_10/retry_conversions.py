"""Conversions on the GPU and under a progress-aware budget (D-170): playback copies that failed or were
skipped since the last retry, and hover previews stopped by their former 5-minute limit, are tried again
with fresh attempts. Conversions interrupted by the update are released at once instead of waiting for
their contract-7 lease (up to hours): the update stops the media workers before migrating (apply_release),
so no worker still holds them; their attempts are kept. Only task states change; originals and finished
derivatives are untouched."""

import frappe

from cloudy_core.patches.v0_9 import retry_media_failures


def execute():
	retry_media_failures.execute()
	motion = frappe.db.count("Cloudy Media Item", {"motion": "failed"})
	frappe.db.sql(
		"""update `tabCloudy Media Item` set motion = 'pending', motion_attempts = 0, motion_leased_until = null
		where motion = 'failed'"""
	)
	print(f"cloudy: hover previews retried: {motion}")
	play = frappe.db.count("Cloudy Media Item", {"playback": "processing"})
	motion = frappe.db.count("Cloudy Media Item", {"motion": "processing"})
	frappe.db.sql(
		"""update `tabCloudy Media Item` set playback = 'pending', play_leased_until = null
		where playback = 'processing'"""
	)
	frappe.db.sql(
		"""update `tabCloudy Media Item` set motion = 'pending', motion_leased_until = null
		where motion = 'processing'"""
	)
	print(f"cloudy: interrupted conversions released: {play} playback, {motion} hover previews")
