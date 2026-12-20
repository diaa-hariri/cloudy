"""The OCR worker reports Smart Scan pages (D-192, D-194) through the Lens route. The test lives in Lens: Core
never imports Lens (test_installation)."""

import unittest
import uuid

from cloudy_core.api.schema import SchemaError, validate

from cloudy_lens.api import ROUTES


class TestOcrRoute(unittest.TestCase):
	def test_the_ocr_route_accepts_scan_pages(self):
		"""Its body schema takes both kinds of id: assets and scan pages, nothing that could escape the folder."""
		route = next(r for r in ROUTES if r.path == "internal/lens/ocr/report")
		validate(route.body, {"results": [{"asset": f"scan:{uuid.uuid4()}:0", "lines": []}]})
		validate(route.body, {"results": [{"asset": str(uuid.uuid4()), "lines": []}]})
		validate(route.body, {"results": [{"asset": f"scan:{uuid.uuid4()}:0:7", "lines": []}]})
		for bad in ("scan:../x:0", f"scan:{uuid.uuid4()}:0:8", f"scan:{uuid.uuid4()}:0:1:2"):
			with self.assertRaises(SchemaError):
				validate(route.body, {"results": [{"asset": bad, "lines": []}]})
