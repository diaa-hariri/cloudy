"""ThumbHash placeholders (Cloudy Media Item.thumbhash) for photos and videos whose gallery tile already
exists: the media worker's tile task (contract 5) reuses each tile and returns its placeholder, in the idle
lane after new uploads. Originals, previews and analyses are untouched."""

from cloudy_core.storage import media


def execute():
	media.queue_placeholders()
