"""Smart Scan contract (tests/scan-contract): the answers the engine gives for synthetic documents, which the iPhone
and web tests decode. The test fails when the engine's answer changes without the contract file being regenerated
(`./cloudy.sh scan-contract`), so a change of shape always reaches the clients' tests."""

import datetime as dt
import json
import os
import unittest
from pathlib import Path

from cloudy_core.docintel.analyze import analyze

CONTRACT = Path(os.environ.get("CLOUDY_REPO", "/workspace/cloudy")) / "tests" / "scan-contract"


def envelope(case: dict) -> dict:
	"""An analysis as `GET scan/analyses/{id}` gives it once ready (service.view)."""
	result = analyze(
		lines=case["lines"],
		source=case["source"],
		today=dt.date.fromisoformat(case["today"]),
		people=case["people"],
		lang=case["lang"],
		hints=case.get("hints") or [],
		me=case.get("me"),
	)
	result["unread_pages"] = 0
	return {
		"id": f"contract-{case['name']}",
		"source": case["source"],
		"state": "ready",
		"pages": 1,
		"pages_read": 1,
		"expires_at": "2027-01-01 00:00:00",
		"destinations": ["agenda", "tempo", "drive"],
		"drive_file": None,
		"result": result,
		"duplicates": [],
	}


def generate() -> dict:
	cases = json.loads((CONTRACT / "documents.json").read_text())["cases"]
	return {"analyses": {c["name"]: envelope(c) for c in cases}}


def regenerate() -> None:
	"""`bench execute cloudy_core.tests.test_scan_contract.regenerate` (through ./cloudy.sh scan-contract)."""
	text = json.dumps(generate(), ensure_ascii=False, indent=1, sort_keys=True) + "\n"
	(CONTRACT / "analyses.json").write_text(text)
	print(f"wrote {CONTRACT / 'analyses.json'}")


class TestScanContract(unittest.TestCase):
	def test_contract_file_matches_the_engine(self):
		stored = json.loads((CONTRACT / "analyses.json").read_text())
		fresh = json.loads(json.dumps(generate(), ensure_ascii=False))
		self.assertEqual(
			sorted(stored["analyses"]), sorted(fresh["analyses"]), "regenerate: ./cloudy.sh scan-contract"
		)
		for name, analysis in fresh["analyses"].items():
			self.assertEqual(
				stored["analyses"][name], analysis, f"{name}: regenerate with ./cloudy.sh scan-contract"
			)

	def test_matched_account_is_an_object(self):
		"""The shape the iPhone failed to decode (2026-12-20): kept explicit here."""
		a = generate()["analyses"]["dental_card_eligible_account"]["result"]["appointment"]
		self.assertEqual(a["person_account"]["value"], {"id": "acc-mia", "name": "Mia Testeur"})
		ambiguous = generate()["analyses"]["two_eligible_accounts_named"]["result"]["appointment"]
		self.assertIsNone(ambiguous["person_account"]["value"])
		self.assertEqual(
			{p["id"] for p in ambiguous["person_account"]["alternatives"]}, {"acc-marie", "acc-paul"}
		)
