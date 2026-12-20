# ruff: noqa: E741
"""One document's text, normalised once for every recogniser (D-192).

Input is the layout shared by doctext (PDF text layer, server OCR) and the iPhone's on-device recognition:
{"pages": [{"w", "h", "lines": [{"t", "x", "y", "s"}]}]}, or plain lines. Nothing here keeps the text beyond
the analysis that uses it.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field

from cloudy_core.docintel import naming

MAX_PAGES = 8
MAX_LINES = 600
MAX_LINE = 300

# Words that tell the language of a document (whole words, folded).
LANG_WORDS = {
	"fr": {
		"le",
		"la",
		"les",
		"des",
		"votre",
		"vous",
		"rendez",
		"facture",
		"merci",
		"pour",
		"avec",
		"date",
		"montant",
	},
	"en": {"the", "your", "you", "and", "appointment", "invoice", "please", "for", "with", "amount", "due"},
	"de": {
		"der",
		"die",
		"das",
		"und",
		"ihr",
		"ihre",
		"sie",
		"termin",
		"rechnung",
		"bitte",
		"betrag",
		"fur",
		"mit",
	},
}


@dataclass
class Line:
	text: str  # as read, cleaned
	folded: str  # lower case, no accents, Arabic folded, Western digits
	page: int
	index: int  # position in the whole document
	y: float = 0.0
	size: float = 0.0
	confidence: float = (
		1.0  # the reader's own confidence (on-device recognition, handwriting); 1 when unknown
	)


@dataclass
class Document:
	lines: list[Line]
	language: str  # fr | en | de | ar | unknown
	layout: dict | None = None
	extra: dict = field(default_factory=dict)

	@property
	def texts(self) -> list[str]:
		return [l.text for l in self.lines]

	@property
	def folded(self) -> list[str]:
		return [l.folded for l in self.lines]

	@property
	def empty(self) -> bool:
		return sum(len(l.text) for l in self.lines) < 12


def clean(text: str) -> str:
	t = unicodedata.normalize("NFC", text or "")
	t = "".join(ch for ch in t if unicodedata.category(ch) not in ("Cc", "Cf", "Cs", "Co") or ch == "\t")
	t = t.translate(naming.ARABIC_DIGITS).replace("\u00a0", " ").replace("\u202f", " ")
	t = t.replace("\u066b", ",").replace("\u066c", "'")  # Arabic decimal and thousands separators
	return re.sub(r"[ \t]+", " ", t).strip()[:MAX_LINE]


def _num(v, default=0.0) -> float:
	try:
		return float(v)
	except TypeError, ValueError:
		return default


def rows(page: dict) -> list[dict]:
	"""A page's boxes as reading rows, whatever its size or orientation (card, receipt, A4, landscape): boxes on the
	same baseline ("Date :" | "19.01.2027" on a card, an item and its price on a receipt) become one row, right to
	left in Arabic. Only the order of coordinates matters (top-left origin, any unit), never the page's size."""
	boxes = [b for b in (page.get("lines") or []) if str(b.get("t") or "").strip()]
	boxes.sort(key=lambda b: (_num(b.get("y")), _num(b.get("x"))))
	out: list[list[dict]] = []
	for b in boxes:
		y, s = _num(b.get("y")), _num(b.get("s"), 10.0) or 10.0
		row = out[-1] if out else None
		if row and abs(y - _num(row[0].get("y"))) <= max(1.5, 0.4 * s):
			# Two columns of prose stay apart; a label and its value, or an item and its price, are one row.
			if not (
				len(str(b.get("t")).strip()) >= 20 and any(len(str(r.get("t")).strip()) >= 20 for r in row)
			):
				row.append(b)
				continue
		out.append([b])
	merged = []
	for row in out:
		text = " ".join(str(r.get("t")) for r in row)
		rtl = sum(1 for ch in text if "\u0600" <= ch <= "\u06ff") > sum(
			1 for ch in text if ch.isascii() and ch.isalpha()
		)
		row.sort(key=lambda r: _num(r.get("x")), reverse=rtl)
		merged.append(
			{
				"t": " ".join(str(r.get("t")).strip() for r in row),
				"y": _num(row[0].get("y")),
				"s": max(_num(r.get("s")) for r in row),
				"c": min(_num(r.get("c"), 1.0) for r in row),
			}
		)
	return merged


def from_layout(layout: dict | None = None, lines: list[str] | None = None) -> Document:
	"""A Document from a layout (positions known, any number of pages: both sides of a card, a long invoice) or from
	plain lines."""
	out: list[Line] = []
	pages = ((layout or {}).get("pages") or [])[:MAX_PAGES]
	if pages:
		for p, page in enumerate(pages):
			for raw in rows(page):
				t = clean(raw["t"])
				if t:
					c = max(0.0, min(1.0, raw["c"]))
					out.append(Line(t, naming.fold(t), p, len(out), raw["y"], raw["s"], c))
				if len(out) >= MAX_LINES:
					break
	else:
		for raw in (lines or [])[:MAX_LINES]:
			t = clean(str(raw))
			if t:
				out.append(Line(t, naming.fold(t), 0, len(out)))
	return Document(out, detect_language(out), layout if pages else None)


def detect_language(lines: list[Line]) -> str:
	text = " ".join(l.text for l in lines)
	arabic = sum(1 for ch in text if "\u0600" <= ch <= "\u06ff")
	latin = sum(1 for ch in text if ch.isalpha() and ch.isascii())
	if arabic and arabic >= latin * 0.6:
		return "ar"
	words = re.findall(r"[a-z]+", " ".join(l.folded for l in lines))
	scores = {lang: sum(1 for w in words if w in vocab) for lang, vocab in LANG_WORDS.items()}
	best = sorted(scores.items(), key=lambda x: -x[1])
	if not best or best[0][1] == 0:
		return "unknown"
	return best[0][0]
