# ruff: noqa: RUF001, E741, B007, B905, RUF007
# (Arabic letters are content, not look-alikes; the rules are kept as validated in the Cloudy Scan Bridge.)
"""Cloudy Scan Bridge: general document-title extraction from the page layout (no document categories needed).

Input: layout.py output, the OCR text lines of every page with position and size. Output: a title name or None.
Signals, all relative to the page itself:
  * page roles: payment slips (QR-bill, Récépissé, Zahlteil...) and near-empty pages support the primary document
    and are not used for naming; a later page with its own prominent heading is a second document in the batch;
  * headings: clearly larger than the body text, or slightly larger and set apart by white space, near the top,
    not part of a letterhead/address block, not a salutation, date, label or closing line;
  * subject lines: Objet / Concerne / Betreff / Subject / Re / الموضوع;
  * issuer: a known name (naming.ISSUERS), an organisation line of the letterhead, or a header repeated on every page.
Noise is rejected before anything is used: lines in a script that is foreign to the page (barcodes read as Arabic),
mixed letter-digit fragments ("1a"), lines with too few real words. Nothing is translated, completed or guessed.
"""

from __future__ import annotations

import re
import statistics
import unicodedata

LATIN = re.compile(r"[A-Za-zÀ-ÖØ-öø-ÿĀ-ž]")
ARABIC = re.compile(r"[\u0600-\u06FF]")
WORD = re.compile(
	r"(?=[^\W\d_]{2})[^\W\d_]+(?:['’-][^\W\d_]+)*|[^\W\d_]['’][^\W\d_]{2,}(?:-[^\W\d_]+)*"
)  # words, also l'acte, Procès-verbal

SLIP_RX = [
	r"section paiement",
	r"\brecepisse\b",
	r"\bzahlteil\b",
	r"\bempfangsschein\b",
	r"payment part",
	r"\breceipt\b.*\b(account|payable)\b",
	r"compte / payable",
	r"konto / zahlbar",
	r"account / payable",
	r"payable par\b",
	r"zahlbar durch",
	r"payable by\b",
	r"bulletin de versement",
	r"einzahlungsschein",
	r"point de depot",
	r"annahmestelle",
	r"acceptance point",
]
SALUTATION = re.compile(
	r"^(madame|monsieur|mesdames|messieurs|chere?s?|sehr geehrte|liebe|dear|hello|bonjour|"
	r"السيد|السيده|تحيه)\b",
	re.I,
)
CLOSING = re.compile(
	r"(veuillez agreer|salutations|freundlichen grussen|sincerely|regards|cordialement|"
	r"mit freundlichen|avec nos|meilleures)",
	re.I,
)
DATE_LINE = re.compile(
	r"^[^\d]{0,30},? (le|den|am)?\s*\d{1,2}(er|\.)?\s+\w+\.?\s+\d{4}\s*$|^\d{1,2}[./]\d{1,2}[./]\d{4}$"
)
LABEL = re.compile(r"^[^:]{1,30}\s:\s?\S|^(n°|nr\.?|no\.?|ref\.?|tel\.?|fax|iban|e-?mail)\b", re.I)
SUBJECT = re.compile(r"^\s*(?:objet|concerne|betrifft|betreff|subject|re|الموضوع)\s*:\s*(.{3,90}?)\s*$", re.I)
PERSON_LINE = re.compile(r"^(m\.|mme|mlle|monsieur|madame|herr|frau|mr\.?|mrs\.?|ms\.?)\s", re.I)
ORG_WORDS = re.compile(
	r"^(administration|office|service|departement|direction|secretariat|universite|ecole|"
	r"college|ville de|commune de|caisse|banque|assurances?|hopital|clinique|fondation|"
	r"association|tribunal|police|registre|amt|verwaltung|steueramt|gemeinde|stadt|"
	r"universitat|schule|bank|versicherung|ministry|department|university|school|city of|"
	r"bureau|centre|center|institut|institute|agence|agency|federation)\b",
	re.I,
)


def _fold(s: str) -> str:
	s = unicodedata.normalize("NFKD", s)
	return (
		"".join(c for c in s if unicodedata.category(c) != "Mn").lower().replace("’", "'").replace("‘", "'")
	)


def _script(lines: list[dict]) -> str:
	lat = sum(len(LATIN.findall(l["t"])) for l in lines)
	ara = sum(len(ARABIC.findall(l["t"])) for l in lines)
	return "ara" if ara > lat else "lat"


def clean_text(t: str) -> str:
	t = "".join(
		c for c in unicodedata.normalize("NFC", t) if unicodedata.category(c) not in ("Cc", "Cf", "Co", "Cs")
	)
	t = re.sub(r"^[\s‘’'\"“”«»*•·>|=_\-–—]+|[\s‘’'\"“”«»*•·|=_\-–—:;,]+$", "", t)
	return re.sub(r"\s+", " ", t)


def plausible(t: str, script: str) -> bool:
	"""Real words in the page's script; no OCR fragments mixing letters and digits (model codes like M183fw pass)."""
	t = clean_text(t)
	letters = len(LATIN.findall(t)) + len(ARABIC.findall(t))
	if letters < 4:
		return False
	own = len((ARABIC if script == "ara" else LATIN).findall(t))
	if own < 0.85 * letters:
		return False
	toks = t.split()
	words = [w for w in toks if WORD.fullmatch(w.strip("()[],.;:!?'’-"))]
	if not words or len(words) < 0.6 * len(toks):
		return False
	for w in toks:
		w = w.strip("()[],.;:!?'’")
		if re.search(r"\d", w) and re.search(r"[^\W\d_]", w):
			if not re.fullmatch(r"[A-Z][A-Za-z]*\d+[A-Za-z]*|\d+(er|e|ème|eme|st|nd|rd|th)|[A-Za-z]+-\d+|\d+[A-Za-z]{1,3}\.?",
                                w) or re.fullmatch(r"\d[a-z]", w):  # fmt: skip
				return False
	return True


def page_role(page: dict) -> str:
	"""primary | slip | empty"""
	real = [l for l in page["lines"] if WORD.search(l["t"])]
	if len(real) < 4:
		return "empty"
	txt = "\n".join(_fold(l["t"]) for l in page["lines"])
	return "slip" if sum(bool(re.search(rx, txt)) for rx in SLIP_RX) >= 2 else "primary"


def _body(lines: list[dict], all_lines: list[dict]) -> tuple[float, float]:
	"""Body text size (clean lines) and typical line spacing (all lines, lower quartile: paragraphs, not gaps)."""
	sizes = [l["s"] for l in lines] or [10.0]
	ys = sorted({round(l["y"]) for l in all_lines})
	gaps = sorted(b - a for a, b in zip(ys, ys[1:]) if b - a > 2)
	return statistics.median(sizes), (gaps[len(gaps) // 4] if gaps else 12.0)


def headings(page: dict, script: str, header_keys: set[str]) -> list[dict]:
	"""Heading candidates of a page, best first: {"t", "score", "prominence", "y"}."""
	lines = [l for l in page["lines"] if plausible(l["t"], script)]
	if len(lines) < 3:
		return []
	body, gap = _body(lines, page["lines"])
	h = page["h"] or 842.0
	out = []
	for i, l in enumerate(lines):
		t = clean_text(l["t"])
		f = _fold(t)
		if (len(t) > 90 or len(t.split()) > 12 or l["y"] > 0.6 * h or re.sub(r"\s", "", f) in header_keys
                or SALUTATION.search(f) or CLOSING.search(f) or DATE_LINE.search(f) or LABEL.search(t)
                or SUBJECT.match(t) or PERSON_LINE.match(t) or t.endswith((",", ";"))
                or (t.endswith(".") and len(t.split()) > 6)):  # fmt: skip
			continue
		prom = l["s"] / body
		above = [o for o in page["lines"] if 0 < l["y"] - o["y"] <= 1.5 * gap and abs(o["x"] - l["x"]) < 40]
		below = [o for o in page["lines"] if 0 < o["y"] - l["y"] <= 1.5 * gap and abs(o["x"] - l["x"]) < 40]
		in_block = bool(above or below)
		prev_gap = min((l["y"] - o["y"] for o in page["lines"] if o["y"] < l["y"] - 2), default=h)
		next_gap = min((o["y"] - l["y"] for o in page["lines"] if o["y"] > l["y"] + 2), default=h - l["y"])
		isolated = prev_gap >= 2 * gap and next_gap >= 1.5 * gap
		letterhead = l["y"] < 0.2 * h
		if prom >= 1.6 and not (in_block and letterhead):
			kind = "large"
		elif prom >= 1.1 and isolated and not in_block:
			kind = "spaced"
		else:
			continue
		score = 2 * prom + (1 if isolated else 0) + (1 - l["y"] / h)
		out.append(
			{"t": t, "score": round(score, 2), "prominence": round(prom, 2), "y": l["y"], "kind": kind}
		)
	return sorted(out, key=lambda x: -x["score"])


def subject(pages: list[dict]) -> str | None:
	for p in pages[:2]:
		for l in p["lines"]:
			m = SUBJECT.match(clean_text(l["t"]))
			if m:
				return clean_text(m[1])
	return None


def running_header(pages: list[dict], script: str) -> str | None:
	"""A line printed near the top of every primary page (at least two): a product, organisation or form name."""
	if len(pages) < 2:
		return None
	seen: dict[str, list[str]] = {}
	for p in pages:
		keys = set()
		for l in p["lines"]:
			if l["y"] < 0.15 * (p["h"] or 842) and plausible(l["t"], script):
				k = re.sub(r"\s", "", _fold(clean_text(l["t"])))
				if len(k) >= 6 and k not in keys:
					keys.add(k)
					seen.setdefault(k, []).append(clean_text(l["t"]))
	common = [v for v in seen.values() if len(v) == len(pages)]
	if len(common) != 1:
		return None
	return min(common[0], key=lambda v: (v.count(" "), v))  # OCR adds spaces more often than it drops them


def org_line(page: dict, script: str) -> str | None:
	"""The most prominent organisation line in the letterhead ("Administration fiscale cantonale")."""
	h = page["h"] or 842.0
	persons = [l for l in page["lines"] if PERSON_LINE.match(clean_text(l["t"]))]
	cands = []
	for l in page["lines"]:
		t = clean_text(l["t"])
		if (
			l["y"] > 0.25 * h
			or not plausible(t, script)
			or len(t.split()) > 8
			or not ORG_WORDS.match(_fold(t))
		):
			continue
		if any(abs(p["x"] - l["x"]) < 40 and abs(p["y"] - l["y"]) < 60 for p in persons):
			continue  # the addressee's block
		cands.append((l["s"], -l["y"], t))
	if not cands:
		return None
	cands.sort(reverse=True)
	if len(cands) > 1 and cands[1][0] >= cands[0][0] * 0.95:
		return None  # several organisation lines of the same size: no reliable choice
	return cands[0][2]


def known_issuer(page: dict, issuers: dict[str, list[str]], fold) -> str | None:
	"""The known organisation printed most prominently in the letterhead (the sender, not its parent authority);
	two different ones at the same size: none."""
	h = page["h"] or 842.0
	hits = []
	for l in page["lines"]:
		if l["y"] > 0.3 * h:
			continue
		f = fold(l["t"])
		for name, rxs in issuers.items():
			if any(re.search(rx, f) for rx in rxs):
				hits.append((l["s"], name))
	if not hits:
		return None
	hits.sort(reverse=True)
	top = {n for sz, n in hits if sz >= hits[0][0] * 0.95}
	return top.pop() if len(top) == 1 else None


def title_parts(layout: dict) -> dict:
	"""{"primary": [page idx], "slips": n, "heading", "second", "subject", "header", "org", "pages"} (values may be None)."""
	pages = layout.get("pages") or []
	roles = [page_role(p) for p in pages]
	prim = [i for i, r in enumerate(roles) if r == "primary"]
	if not prim:
		return {"primary": [], "slips": roles.count("slip")}
	script = _script([l for i in prim for l in pages[i]["lines"]])
	pp = [pages[i] for i in prim]
	header = running_header(pp, script)
	hkeys = {re.sub(r"\s", "", _fold(header))} if header else set()
	first = headings(pp[0], script, hkeys)
	heading = first[0]["t"] if first else None
	second = None
	for p in pp[1:]:  # another document in the same batch: its own large heading at the top of a later page
		hs = [
			x for x in headings(p, script, hkeys) if x["kind"] == "large" and x["y"] < 0.25 * (p["h"] or 842)
		]
		if hs and (not heading or _fold(hs[0]["t"]) != _fold(heading)):
			second = hs[0]["t"]
			break
	return {
		"primary": prim,
		"slips": roles.count("slip"),
		"heading": heading,
		"second": second,
		"subject": subject(pp),
		"header": header,
		"org": org_line(pp[0], script),
		"script": script,
	}
