"""Full metadata (capture settings, software, encoding, video streams) for photos and videos processed
before the media worker's "meta" task existed; it runs when the worker has nothing more urgent."""

from cloudy_core.storage import media


def execute():
	media.queue_meta()
