"""Look for faces in every existing photo and video (the face worker works through them in the background)."""

from cloudy_lens import faces


def execute():
	faces.queue()
