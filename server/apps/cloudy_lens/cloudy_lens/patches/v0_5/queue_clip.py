"""Smart search: embed every existing photo and video (the clip worker works through them in the background)."""

from cloudy_lens import clip


def execute():
	clip.ensure_table()
	clip.queue()
