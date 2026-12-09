"""Gallery tiles (tile.webp, the picture's own proportions) for photos and videos processed before the
media worker's "tile" task existed; made from the existing previews, before other background work."""

from cloudy_core.storage import media


def execute():
	media.queue_tiles()
