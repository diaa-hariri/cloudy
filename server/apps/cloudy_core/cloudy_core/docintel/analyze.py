# ruff: noqa: E741
"""Structured analysis of one document (D-192): its kind, the suggested destination and the proposed fields.

analyze(layout|lines, source, today, people, lang) -> dict. `source` is where the scan was started: "agenda" and
"tempo" are strong evidence for their destination; "home" lets the content decide; "drive" proposes actions on a
file that is already stored. The result holds values read from the document only; it is returned to the person who
asked and never stored or logged.
"""

from __future__ import annotations

import datetime as dt
import re

from cloudy_core.docintel import appointment, document, naming, obligation
from cloudy_core.docintel import fields as F

SOURCES = ("agenda", "tempo", "home", "drive")
CONTRACT = (
	2  # raised when the shape of the result changes (web and iPhone read it); 2: appointment.auto (D-195)
)

APPOINTMENT_WORDS = re.compile(
	r"rendez-?vous|\brdv\b|convocation|consultation|appointment|termin\b|terminbestatigung|sprechstunde|"
	r"vorladung|einladung zum|invitation to|you are (invited|expected)|vous etes (attendu|convoque|invite)|"
	r"merci de vous presenter|please (arrive|attend)|bitte erscheinen|موعد|مقابله|يرجى الحضور"
)
OBLIGATION_WORDS = re.compile(
	r"\bfacture\b|\brechnung\b|\binvoice\b|a payer|zu bezahlen|amount due|montant du|zahlbar|payable|"
	r"echeance|due date|renouvel|renew|expir|abonnement|subscription|prime|pramie|premium|mahnung|rappel de paiement|"
	r"فاتوره|المبلغ المستحق|تجديد|اشتراك"
)


def _score(doc: document.Document, rx: re.Pattern) -> int:
	return sum(len(rx.findall(t)) for t in doc.folded) + sum(2 for t in doc.folded[:12] if rx.search(t))


def classify(doc: document.Document, appt: dict, obl: dict, source: str) -> dict:
	a = _score(doc, APPOINTMENT_WORDS) + (2 if appt["start"] and appt["start"]["value"] else 0)
	o = _score(doc, OBLIGATION_WORDS) + (2 if obl["amount"] and obl["amount"]["value"] else 0)
	o += 1 if obl["suggested_due"] and obl["suggested_due"]["value"] else 0
	kind = "unknown"
	if doc.empty:
		kind = "empty"
	elif (obl["document_type"] or {}).get("value") == "receipt" and a < 3:
		kind = "receipt"  # already paid: kept in Drive, nothing to remind
	elif a >= 3 and a >= o + 2:
		kind = "appointment"
	elif o >= 3 and o >= a + 2:
		kind = "obligation"
	elif a >= 3 and o >= 3:
		kind = "mixed"
	elif a + o >= 1:
		kind = "weak"
	else:
		kind = "general"
	destination, confidence = {
		"appointment": ("agenda", F.HIGH if a >= 6 else F.MEDIUM),
		"obligation": ("tempo", F.HIGH if o >= 6 else F.MEDIUM),
		"mixed": (None, F.LOW),
		"weak": (None, F.LOW),
		"general": ("drive", F.MEDIUM),
		"receipt": ("drive", F.MEDIUM),
		"unknown": ("drive", F.LOW),
		"empty": (None, F.LOW),
	}[kind]
	if source in ("agenda", "tempo"):
		# The place the person started from is strong evidence; a clear contrary reading is only reported.
		contrary = (source == "agenda" and kind == "obligation") or (
			source == "tempo" and kind == "appointment"
		)
		return {
			"kind": kind,
			"destination": source,
			"confidence": F.LOW if contrary else F.HIGH,
			"suggestion": ("tempo" if source == "agenda" else "agenda") if contrary else None,
			"scores": {"appointment": a, "obligation": o},
		}
	suggestions = [
		d
		for d, ok in (
			("agenda", kind in ("appointment", "mixed")),
			("tempo", kind in ("obligation", "mixed")),
		)
		if ok
	]
	return {
		"kind": kind,
		"destination": destination,
		"confidence": confidence,
		"suggestions": suggestions,
		"scores": {"appointment": a, "obligation": o},
	}


def document_type(doc: document.Document) -> str | None:
	"""The naming engine's document type (identity card, invoice, medical…), shared with Drive's names."""
	t, _ = naming.classify(
		"\f".join(
			"\n".join(l.text for l in doc.lines if l.page == p) for p in sorted({l.page for l in doc.lines})
		),
		naming.DOC_TYPES,
	)
	return t["key"] if t else None


UNCERTAIN_READING = 0.5  # below this reader confidence, a value read from the line is only a proposal


def _flag_uncertain(node, doc: document.Document) -> None:
	"""A field read from a line the reader was unsure of (handwriting, a poor scan) is low confidence, whatever the
	rules said: the person confirms it."""
	if isinstance(node, list):
		for x in node:
			_flag_uncertain(x, doc)
		return
	if not isinstance(node, dict):
		return
	if "confidence" in node and "value" in node and isinstance(node.get("line"), int):
		i = node["line"]
		if 0 <= i < len(doc.lines) and doc.lines[i].confidence < UNCERTAIN_READING:
			node["confidence"] = F.LOW
			node["note"] = "uncertain_reading"
		return
	for x in node.values():
		_flag_uncertain(x, doc)


def analyze(
	layout: dict | None = None,
	lines: list[str] | None = None,
	source: str = "home",
	today: dt.date | None = None,
	people: list[dict] | None = None,
	lang: str = "en",
	hints: list[str] | None = None,
	me: str | None = None,
) -> dict:
	"""`people`: accounts that can use Agenda ({id, name}); `hints`: names the person configured for their documents
	(never accounts); `me`: the scanning person's account id."""
	if source not in SOURCES:
		raise ValueError("source")
	today = today or dt.date.today()
	doc = document.from_layout(layout, lines)
	appt = appointment.extract(doc, today, people or [], hints or [], me, lang)
	obl = obligation.extract(doc, today, lang)
	_flag_uncertain(appt, doc)
	_flag_uncertain(obl, doc)
	classification = classify(doc, appt, obl, source)
	appt["auto"] = appointment.auto(appt, classification, me)
	return {
		"contract": CONTRACT,
		"language": doc.language,
		"empty": doc.empty,
		"document_type": document_type(doc) if not doc.empty else None,
		"classification": classification,
		"appointment": appt,
		"obligation": obl,
		"pages": len({l.page for l in doc.lines}),
		"uncertain_lines": sum(1 for l in doc.lines if l.confidence < UNCERTAIN_READING),
	}
