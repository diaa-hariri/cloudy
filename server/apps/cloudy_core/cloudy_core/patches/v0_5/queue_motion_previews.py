"""Hover previews (motion.mp4) for videos processed before they existed; the worker makes them in the
background, after interactive work."""

from cloudy_core.storage import media


def execute():
	media.queue_motion()
