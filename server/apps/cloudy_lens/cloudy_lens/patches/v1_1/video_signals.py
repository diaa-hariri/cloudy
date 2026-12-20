"""Lens classifier (D-175): text recognition queued once for existing videos (their preview frame), and the
metadata of videos read before media contract 9 read again for their source marks (container headers only).
Both are background work for the workers; nothing the owner made changes."""

from cloudy_core.storage import media

from cloudy_lens import ocr


def execute():
	print("cloudy: video text recognition queued:", ocr.queue(missing_only=True))
	print("cloudy: video metadata queued for source marks:", media.queue_video_signals())
