"""Scanned document naming engine (D-174, D-182): the Cloudy Scan Bridge's cases, synthetic data only."""

import contextlib
import importlib
import io
import unittest


class TestScanNamingEngine(unittest.TestCase):
	def run_cases(self, module: str) -> None:
		out = io.StringIO()
		with contextlib.redirect_stdout(out):
			cases = importlib.reload(importlib.import_module(f"cloudy_drive.tests.{module}"))
		failures = [line for line in out.getvalue().splitlines() if line.startswith("FAIL")]
		self.assertTrue(cases.ok and not failures, "\n".join(failures))
		self.assertGreater(out.getvalue().count("PASS"), 10)

	def test_recognition_fields_privacy_and_labels(self):
		self.run_cases("scan_naming_cases")

	def test_titles_from_the_page_layout(self):
		self.run_cases("scan_title_cases")
