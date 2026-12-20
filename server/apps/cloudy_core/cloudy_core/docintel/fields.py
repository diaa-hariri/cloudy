# ruff: noqa: RUF001
# (Arabic letters are content, not look-alikes.)
"""Recognisers shared by the Agenda and Tempo extractors (D-192): deterministic, local, no model.

Every value comes with a confidence (high | medium | low), its alternatives and the line it was read from. A value
that is not written in the document is never produced: a missing year is only completed when the weekday confirms
it (otherwise the date is marked "year_assumed"), a due date is computed only from written payment terms, an amount
needs a currency or an amount label next to it. Ambiguity (day and month order, several candidates) is reported, not
resolved by guessing.
"""

from __future__ import annotations

import datetime as dt
import re
from dataclasses import dataclass

from cloudy_core.docintel import naming
from cloudy_core.docintel.document import Document, Line

HIGH, MEDIUM, LOW = "high", "medium", "low"
RANK = {HIGH: 3, MEDIUM: 2, LOW: 1}


def field(
	value, confidence=HIGH, line: int | None = None, alternatives=None, note: str | None = None
) -> dict:
	return {
		"value": value,
		"confidence": confidence,
		"line": line,
		"alternatives": list(alternatives or []),
		"note": note,
	}


EMPTY = None


def lower(a: str, b: str) -> str:
	return a if RANK[a] <= RANK[b] else b


# --- dates ------------------------------------------------------------------------------------------------------

WEEKDAYS = {
	**dict.fromkeys(["lundi", "monday", "montag", "mon", "lun", "الاثنين", "الإثنين", "اثنين"], 0),
	**dict.fromkeys(["mardi", "tuesday", "dienstag", "tue", "tues", "mar", "الثلاثاء", "ثلاثاء"], 1),
	**dict.fromkeys(["mercredi", "wednesday", "mittwoch", "wed", "mer", "الاربعاء", "اربعاء"], 2),
	**dict.fromkeys(["jeudi", "thursday", "donnerstag", "thu", "thurs", "jeu", "الخميس", "خميس"], 3),
	**dict.fromkeys(["vendredi", "friday", "freitag", "fri", "ven", "الجمعه", "جمعه"], 4),
	**dict.fromkeys(["samedi", "saturday", "samstag", "sat", "sam", "السبت", "سبت"], 5),
	**dict.fromkeys(["dimanche", "sunday", "sonntag", "sun", "dim", "الاحد", "احد"], 6),
}
WEEKDAY_RE = "|".join(sorted((re.escape(naming.fold(w)) for w in WEEKDAYS), key=len, reverse=True))
FOLDED_WEEKDAYS = {naming.fold(k): v for k, v in WEEKDAYS.items()}
MONTH_RE = naming.MONTH_RE
MONTHS = naming.FOLDED_MONTHS

DATE_PATTERNS = (
	# (regex on folded text, order)
	(re.compile(r"(?<!\d)(\d{4})-(\d{2})-(\d{2})(?!\d)"), "ymd"),
	(re.compile(r"(?<![\d.])(\d{1,2})[./-](\d{1,2})[./-](\d{4})(?![\d])"), "dmy"),
	(re.compile(r"(?<![\d.:])(\d{1,2})\.(\d{1,2})\.(\d{2})(?![\d.:])"), "dmyy"),
	(re.compile(r"(?<![\d/])(\d{1,2})/(\d{1,2})/(\d{2})(?![\d/])"), "dmyy"),
	(
		re.compile(
			rf"(?<!\w)(\d{{1,2}})(?:er|\.|st|nd|rd|th)?\s+(?:de\s+)?({MONTH_RE})\.?,?\s+(\d{{4}})(?!\d)"
		),
		"dMy",
	),
	(re.compile(rf"(?<!\w)({MONTH_RE})\.?\s+(\d{{1,2}})(?:st|nd|rd|th)?,?\s+(\d{{4}})(?!\d)"), "Mdy"),
	(
		re.compile(
			rf"(?<!\w)(\d{{1,2}})(?:er|\.|st|nd|rd|th)?\s+(?:de\s+)?({MONTH_RE})(?![\w.]*\s*\d{{4}})(?!\w)"
		),
		"dM",
	),
	(re.compile(rf"(?<!\w)({MONTH_RE})\.?\s+(\d{{1,2}})(?:st|nd|rd|th)?(?![\d,]*\s*\d{{4}})(?!\d)"), "Md"),
	(re.compile(r"(?<![\d./:])(\d{1,2})[./](\d{1,2})\.?(?![\d./:])(?=\s*(?:a|à|um|at|,|\s|$))"), "dm"),
)
# Roles, by the words before a date (same line, or a label line just above). Order matters: first match wins.
ROLES = (
	(
		"birth",
		r"naissance|\bne(e)? le\b|geburt|birth|\bdob\b|ميلاد|valable jusqu|valid (until|thru)|gultig bis",
	),
	(
		"due",
		r"a payer (avant|jusqu|au plus tard)|payable (jusqu|avant|au)|echeance\b(?! du contrat)|delai de paiement|"
		r"date limite|au plus tard le|date d'echeance|due (date|on|by)|payment due|pay(able)? by|please pay by|"
		r"zahlbar (bis|innert|am)|fallig (am|bis)?|zahlungsfrist|zahlungstermin|bitte bis|spatestens|"
		r"تاريخ الاستحقاق|يستحق|اخر موعد (لل)?دفع|الدفع قبل|قبل تاريخ|موعد السداد",
	),
	(
		"renewal",
		r"renouvel|expir|echeance du contrat|fin (du contrat|de l'abonnement)|reconduction|renew|expires?|expiry|"
		r"verlanger|lauft ab|ablauf|vertragsende|تجديد|ينتهي|انتهاء|تنتهي",
	),
	(
		"appointment",
		r"rendez-?vous|\brdv\b|consultation|convocation|convoque|attendu|seance|examen|visite|entretien|"
		r"appointment|scheduled|expected|meeting|visit|session|termin|sprechstunde|untersuchung|besprechung|"
		r"erwartet|vorgeladen|موعد|مقابله|زياره|جلسه|فحص|اجتماع",
	),
	(
		"invoice",
		r"date (de (la )?facture|d'emission|du document|de l'avis)|facture du|rechnungsdatum|rechnung vom|"
		r"invoice date|invoiced|date of (issue|invoice)|issued|ausgestellt|ausstellungsdatum|تاريخ (الفاتوره|الاصدار)",
	),
	("period", naming.PERIOD_CTX.pattern),
	("document", naming.DOC_DATE_CTX.pattern),
)
ROLE_RX = [(r, re.compile(p)) for r, p in ROLES]
DATE_RX = [rx for rx, _ in DATE_PATTERNS[:6]]


@dataclass
class DateHit:
	date: dt.date
	line: int
	start: int
	end: int
	role: str
	confidence: str
	note: str | None = None
	alternative: dt.date | None = None  # the other day/month order
	weekday: int | None = None


def _valid(y, m, d) -> dt.date | None:
	try:
		return dt.date(int(y), int(m), int(d))
	except ValueError, TypeError:
		return None


def _role(doc: Document, line: Line, start: int) -> str:
	before = line.folded[max(0, start - 60) : start]
	best, pos = "plain", -1
	for role, rx in ROLE_RX:
		for m in rx.finditer(before):
			if m.end() > pos:  # the nearest label before the date
				best, pos = role, m.end()
	if best != "plain":
		return best
	# A label alone on a line above ("Date d'échéance :" / "Rendez-vous"), also over a list of dates under it.
	for j in range(line.index - 1, max(-1, line.index - 7), -1):
		prev = doc.lines[j]
		if prev.page != line.page:
			break
		if re.search(r"\d", prev.folded):
			if any(rx.search(prev.folded) for rx in DATE_RX):
				continue  # another item of the same list
			break
		if len(prev.folded) > 45:
			break
		for role, rx in ROLE_RX:
			if rx.search(prev.folded):
				return role
		break
	return "plain"


def find_dates(doc: Document, today: dt.date) -> list[DateHit]:
	hits: list[DateHit] = []
	numeric_dmy_clear = doc.language in ("fr", "de", "ar")
	for line in doc.lines:
		spans: list[tuple[int, int]] = []
		for rx, order in DATE_PATTERNS:
			for m in rx.finditer(line.folded):
				if any(a <= m.start() < b or a < m.end() <= b for a, b in spans):
					continue
				g = m.groups()
				conf, note, alt, year_given = HIGH, None, None, True
				if order == "ymd":
					d = _valid(g[0], g[1], g[2])
				elif order in ("dmy", "dmyy"):
					y = int(g[2]) + (2000 if order == "dmyy" else 0)
					d = _valid(y, g[1], g[0])
					if order == "dmyy":
						conf = MEDIUM
					a = _valid(y, g[0], g[1])
					if d and a and d != a and not numeric_dmy_clear:
						alt, conf, note = a, LOW, "ambiguous_order"
					elif not d and a and not numeric_dmy_clear:
						d, conf, note = a, MEDIUM, "month_first"
				elif order == "dMy":
					d = _valid(g[2], MONTHS[g[1]], g[0])
				elif order == "Mdy":
					d = _valid(g[2], MONTHS[g[0]], g[1])
				else:
					year_given = False
					if order == "dM":
						day, month = int(g[0]), MONTHS[g[1]]
					elif order == "Md":
						day, month = int(g[1]), MONTHS[g[0]]
					else:  # dm: "14.01" (only before a time or the end)
						if spans:
							continue  # beside a full date it is a time written with a dot ("2 déc 2026 13.00")
						day, month = int(g[0]), int(g[1])
						if month > 12:
							continue
					d = None
					for y in (today.year, today.year + 1):
						c = _valid(y, month, day)
						if c and c >= today - dt.timedelta(days=1):
							d = c
							break
				if not d:
					continue
				spans.append((m.start(), m.end()))
				wd = None
				wm = re.search(
					rf"(?<!\w)({WEEKDAY_RE})\.?,?\s*(?:le\s+|den\s+|the\s+)?$", line.folded[: m.start()]
				)
				if wm:
					wd = FOLDED_WEEKDAYS[wm.group(1)]
				if not year_given:
					if wd is not None and d.weekday() == wd:
						conf, note = MEDIUM, "year_from_weekday"
					else:
						conf, note = LOW, "year_assumed"
				elif wd is not None and d.weekday() != wd:
					if alt is not None and alt.weekday() == wd:
						d, alt, conf, note = alt, None, MEDIUM, "order_from_weekday"
					else:
						conf, note = LOW, "weekday_mismatch"
				elif wd is not None and alt is not None and d.weekday() == wd:
					alt, conf, note = None, MEDIUM, "order_from_weekday"
				hits.append(
					DateHit(
						d, line.index, m.start(), m.end(), _role(doc, line, m.start()), conf, note, alt, wd
					)
				)
	return hits


# --- times ------------------------------------------------------------------------------------------------------

T_H = (
	r"(\d{1,2})\s*(?:h|uhr)(?:\s*(\d{2}))?(?![a-z\d])"  # 10h, 10 h 30, 10h30, 10 uhr (not "12 hauptstrasse")
)
T_COLON = r"(\d{1,2})[:.](\d{2})(?!\d)"
T_AMPM = r"(\d{1,2})(?:[:.](\d{2}))?\s*(a\.?\s?m\.?|p\.?\s?m\.?)(?![a-z])"
RANGE_SEP = r"\s*(?:-|–|—|a|à|au|bis|to|until|till|jusqu'?a|الى|حتى|et|and|und)\s*"
TIME_CTX = re.compile(
	r"(?:\ba\b|\bà\b|\bum\b|\bat\b|\bvers\b|\bgegen\b|\bfrom\b|\bde\b|\bvon\b|\bdes\b|\bab\b|الساعه|heure|time|zeit|uhrzeit|horaire)\s*:?\s*$"
)


@dataclass
class TimeHit:
	start: str  # HH:MM
	end: str | None
	line: int
	pos: int
	confidence: str
	note: str | None = None


def _hm(h, m, ampm=None) -> str | None:
	h, m = int(h), int(m or 0)
	if ampm:
		p = ampm.replace(".", "").replace(" ", "")
		if not 1 <= h <= 12:
			return None
		h = (h % 12) + (12 if p.startswith("p") else 0)
	if not (0 <= h <= 23 and 0 <= m <= 59):
		return None
	return f"{h:02d}:{m:02d}"


def _date_spans(text: str) -> list[tuple[int, int]]:
	return [m.span() for rx, _ in DATE_PATTERNS[:6] for m in rx.finditer(text)]


def _times_in(text: str) -> list[tuple[int, int, str, bool]]:
	"""(start, end, HH:MM, explicit) for each time; explicit = written with h, Uhr, am/pm or a colon. Swiss and
	French notations: 13h30, 13 h 30, 13h 30, 13 h30, 13:30; 13.30 only after a time word or beside a date on the
	same line, since a dot also writes dates, amounts and references."""
	out: list[tuple[int, int, str, bool]] = []
	dates = _date_spans(text)
	taken: list[tuple[int, int]] = list(dates)
	ar_pm = re.search(r"مساء|ظهرا|بعد الظهر", text)
	ar_am = re.search(r"صباحا|صباح", text)
	for rx, kind in ((T_AMPM, "ampm"), (T_H, "h"), (T_COLON, "colon")):
		for m in re.finditer(rf"(?<![\d.,:'])(?:{rx})", text):
			if any(a <= m.start() < b for a, b in taken):
				continue
			g = m.groups()
			if kind == "ampm":
				v = _hm(g[0], g[1], g[2])
			elif kind == "h":
				v = _hm(g[0], g[1])
			else:
				if (
					kind == "colon"
					and "." in m.group(0)
					and not re.search(r"uhr|h\b", text[m.end() : m.end() + 5])
				):
					# 10.30 is a time only after a time word ("à 10.30", "um 10.30") or after a date on its line
					# ("Mer 2 déc 2026 13.00"), and never the start of a longer number ("13.30.45", "13.30,50")
					if re.match(r"[.,]\d", text[m.end() :]) or re.search(
						r"(chf|eur|usd|gbp|fr\.?|sfr|€|\$|£|montant|amount|betrag|total)\s*:?\s*$",
						text[: m.start()],
					):
						continue  # a longer number, or an amount ("CHF 13.30")
					if not TIME_CTX.search(text[: m.start()]) and not any(b <= m.start() for _a, b in dates):
						continue
				v = _hm(g[0], g[1])
			if v is None:
				continue
			if kind != "ampm" and (ar_pm or ar_am) and int(v[:2]) <= 12:
				hh = int(v[:2])
				if ar_pm and hh < 12:
					v = f"{hh + 12:02d}{v[2:]}"
			taken.append((m.start(), m.end()))
			out.append((m.start(), m.end(), v, True))
	return sorted(out)


def find_times(doc: Document) -> list[TimeHit]:
	hits: list[TimeHit] = []
	for line in doc.lines:
		text = line.folded
		if re.search(
			r"\b(tel|tél|fax|phone|telefon|هاتف|iban|bic|swift|ref|no\.?|nr\.?)\b[^\n]{0,4}[\d+]", text
		) and not re.search(r"\bh\b|uhr|:\d{2}\s*(?:h|uhr)?\b(?!\d)", text):
			continue
		times = _times_in(text)
		used = set()
		for i, (s, e, v, _explicit) in enumerate(times):
			if i in used:
				continue
			end, note, conf = None, None, HIGH
			if i + 1 < len(times):
				s2, _e2, v2, _ = times[i + 1]
				between = text[e:s2]
				if re.fullmatch(RANGE_SEP, between) or re.fullmatch(r"\s*(?:-|–)\s*", between):
					if v2 > v:
						end = v2
						used.add(i + 1)
						if re.search(r"\b(et|and|und)\b", between) and re.search(
							r"(entre|between|zwischen)\s*$", text[:s]
						):
							note, conf = "window", MEDIUM
					else:
						note, conf = "unclear_range", LOW
				elif re.fullmatch(r"\s*(?:ou|or|oder|او)\s*", between):
					note, conf = "alternatives", LOW
			hits.append(TimeHit(v, end, line.index, s, conf, note))
	return hits


# --- amounts ----------------------------------------------------------------------------------------------------

CURRENCIES = (
	(r"\bchf\b|\bsfr\.?|\bfr\.(?=\s*\d)|\bfrs?\b(?=\s*\d)", "CHF"),
	(r"\beur\b|€|\beuro?s?\b", "EUR"),
	(r"\busd\b|us\$", "USD"),
	(r"\bgbp\b|£", "GBP"),
	(r"\baed\b|درهم|د\.ا", "AED"),
	(r"\bsar\b|ريال|ر\.س", "SAR"),
	(r"\bcad\b", "CAD"),
	(r"\$", "USD?"),
)
CUR_RX = [(re.compile(p), c) for p, c in CURRENCIES]
NUMBER = re.compile(
	r"(?<![\w'.,/])(\d{1,3}(?:[' \u2019](?=\d{3})\d{3}|[.,](?=\d{3}(?!\d))\d{3})*|\d+)(?:([.,])(\d{2}|-|–)(?!\d))?(?![\d/])"
)
AMOUNT_ROLES = (
	(
		"subtotal",
		r"sous-?total|subtotal|zwischensumme|total (ht|hors taxe|net)|montant (ht|net)|net amount|nettobetrag|المجموع الفرعي",
	),
	("tax", r"\btva\b|\bvat\b|\bmwst\b|\bust\b|\btaxe?s?\b|\btax\b|steuer|ضريبه"),
	(
		"paid",
		r"deja paye|acompte (verse|recu)|\bpaye\b|already paid|\bpaid\b|bereits bezahlt|anzahlung|gutschrift|avoir|credit note|مدفوع",
	),
	("discount", r"rabais|remise|escompte|discount|rabatt|skonto|خصم"),
	("fee", r"frais (de rappel|de relance)|mahngebuhr|late fee|reminder fee|رسوم"),
	(
		"due",
		r"montant (a payer|du|ouvert|restant)|total a payer|net a payer|reste a payer|solde (du|a payer|ouvert)?|a payer\b|"
		r"amount (due|payable|to pay|owing)|total due|balance( due)?|please pay|outstanding|"
		r"zu (be)?zahlen|zahlbetrag|offener betrag|ausstehend|rechnungsbetrag|fallig|"
		r"المبلغ (المستحق|الواجب|المطلوب)|الرصيد المستحق|المطلوب (دفعه|سداده)",
	),
	("premium", r"\bprime\b|pramie|premium|cotisation|beitrag|القسط"),
	("total", r"\btotal\b|\bgesamt|\bsumme\b|montant total|grand total|الاجمالي|المجموع"),
	("slip", r"^(montant|betrag|amount|importo)\b|monnaie montant|wahrung betrag|currency amount"),
)
AMOUNT_ROLE_RX = [(r, re.compile(p)) for r, p in AMOUNT_ROLES]


@dataclass
class AmountHit:
	value: float
	currency: str | None
	role: str
	line: int
	explicit_currency: bool


def _number(m: re.Match) -> float | None:
	whole, sep, frac = m.group(1), m.group(2), m.group(3)
	whole = re.sub(r"[' .,\u2019]", "", whole)
	if not whole.isdigit():
		return None
	v = float(whole)
	if sep and frac and frac.isdigit():
		v += int(frac) / 100
	return v


def find_amounts(doc: Document) -> list[AmountHit]:
	hits: list[AmountHit] = []
	for line in doc.lines:
		text = line.folded
		if naming.SENSITIVE.search(line.text) and not re.search(r"\b(chf|eur|usd|gbp|fr\.)\b|€|£|\$", text):
			continue
		curs = [(m.start(), m.end(), c) for rx, c in CUR_RX for m in rx.finditer(text)]
		role = "plain"
		for r, rx in AMOUNT_ROLE_RX:
			if rx.search(text):
				role = r
				break
		prev_slip = False
		if line.index > 0:
			prev = doc.lines[line.index - 1].folded
			prev_slip = bool(
				re.search(
					r"^(monnaie|wahrung|currency|valuta)?\s*(montant|betrag|amount|importo)\s*$", prev.strip()
				)
			) or bool(re.search(r"^(monnaie|wahrung|currency)\s+(montant|betrag|amount)", prev.strip()))
		for m in NUMBER.finditer(text):
			# a date, a time, a percentage, a postcode or a reference is not an amount
			after = text[m.end() : m.end() + 3]
			if re.match(r"\s*%|\s*(h|uhr)\b|[:/]\d", after) or re.search(r"[:/]$", text[: m.start()]):
				continue
			if re.match(r"[./-]\d", text[m.end() : m.end() + 2]):
				continue
			v = _number(m)
			if v is None or v <= 0 or v >= 1e9:
				continue
			near = [c for c in curs if abs(c[0] - m.end()) <= 3 or abs(c[1] - m.start()) <= 3]
			currency = near[0][2] if near else None
			has_decimals = bool(m.group(2))
			if (
				not currency
				and not (role in ("due", "total", "slip", "premium") and has_decimals)
				and not prev_slip
			):
				continue
			if not currency and not has_decimals and 1900 <= v <= 2100:
				continue  # a year
			r = "slip" if prev_slip and role == "plain" else role
			hits.append(AmountHit(round(v, 2), currency, r, line.index, bool(currency)))
	return hits


def doc_currency(doc: Document, hits: list[AmountHit]) -> str | None:
	found = {h.currency for h in hits if h.currency and h.currency != "USD?"}
	if len(found) == 1:
		return found.pop()
	text = " ".join(doc.folded)
	codes = {c for rx, c in CUR_RX if c != "USD?" and rx.search(text)}
	return codes.pop() if len(codes) == 1 else None


def pick_amount(doc: Document, hits: list[AmountHit]) -> tuple[dict | None, dict | None]:
	"""(amount field, currency field): the outstanding amount, never a subtotal, a tax or an amount already paid."""
	if not hits:
		return None, None
	cur_default = doc_currency(doc, hits)

	def pack(cands: list[AmountHit], conf: str, note=None):
		values = sorted({h.value for h in cands})
		best = max(cands, key=lambda h: h.line)  # the last one written (a total comes after its lines)
		chosen = best if len(values) == 1 else None
		currency = (chosen or best).currency or cur_default
		alts = [v for v in values if not chosen or v != chosen.value]
		if chosen is None:
			conf, note = LOW, note or "several_amounts"
		if not (chosen or best).explicit_currency:
			conf = lower(conf, MEDIUM)
		amount = field(chosen.value if chosen else None, conf, (chosen or best).line, alts, note)
		cur = None
		if currency == "USD?":
			cur = field("USD", LOW, (chosen or best).line, ["CAD", "AUD"], "dollar_sign")
		elif currency:
			cur = field(
				currency, HIGH if (chosen or best).explicit_currency else MEDIUM, (chosen or best).line
			)
		return amount, cur

	for roles, conf in ((("due",), HIGH), (("slip",), HIGH), (("premium",), MEDIUM), (("total",), MEDIUM)):
		cands = [h for h in hits if h.role in roles]
		if cands:
			if roles == ("due",):
				# A reminder lists the invoice, the fees and the new total: the last "to pay" amount is the one due.
				fees = [h for h in hits if h.role == "fee"]
				if fees and len({h.value for h in cands}) > 1:
					last = max(cands, key=lambda h: h.line)
					others = sorted({h.value for h in cands if h.value != last.value})
					a = field(last.value, MEDIUM, last.line, others, "with_fees")
					c = (
						field(last.currency or cur_default, HIGH if last.currency else MEDIUM, last.line)
						if (last.currency or cur_default)
						else None
					)
					return a, c
			if roles == ("total",):
				# "Total" lines also include "Total HT"/"Total TVA", already classified apart; the largest total
				# is the amount with taxes.
				values = sorted({h.value for h in cands})
				if len(values) > 1:
					top = max(cands, key=lambda h: h.value)
					return field(top.value, LOW, top.line, values[:-1], "several_totals"), (
						field(top.currency or cur_default, MEDIUM, top.line)
						if (top.currency or cur_default)
						else None
					)
			return pack(cands, conf)
	plain = [h for h in hits if h.role == "plain" and h.explicit_currency]
	if plain:
		values = sorted({h.value for h in plain})
		if len(values) == 1:
			h = plain[0]
			return field(h.value, LOW, h.line, [], "unlabelled"), field(h.currency, MEDIUM, h.line)
		return field(None, LOW, None, values, "several_amounts"), (
			field(cur_default, MEDIUM) if cur_default else None
		)
	return None, (field(cur_default, MEDIUM) if cur_default else None)


# --- recurrence (explicit only) ---------------------------------------------------------------------------------

COMMIT = re.compile(
	r"abonnement|subscription|\babo\b|renouvel|reconduction|renew|auto-?renew|verlanger|prelevement|debit (direct|automatique)|"
	r"direct debit|lastschrift|dauerauftrag|standing order|automatique|automatically|automatisch|membership|cotisation|"
	r"mitgliedschaft|اشتراك|تجديد|يتجدد|تلقائي"
)
NOT_RECURRING = re.compile(
	r"facture mensuelle|releve mensuel|decompte mensuel|monthly (statement|invoice|bill)|monatsrechnung|monatliche rechnung|"
	r"kontoauszug|periode|period|zeitraum|الفتره"
)
UNITS = {
	"day": ("daily", 1),
	"jour": ("daily", 1),
	"tag": ("daily", 1),
	"يوم": ("daily", 1),
	"week": ("weekly", 1),
	"semaine": ("weekly", 1),
	"woche": ("weekly", 1),
	"اسبوع": ("weekly", 1),
	"month": ("monthly", 1),
	"mois": ("monthly", 1),
	"monat": ("monthly", 1),
	"شهر": ("monthly", 1),
	"quarter": ("monthly", 3),
	"trimestre": ("monthly", 3),
	"quartal": ("monthly", 3),
	"year": ("yearly", 1),
	"an": ("yearly", 1),
	"annee": ("yearly", 1),
	"jahr": ("yearly", 1),
	"سنه": ("yearly", 1),
	"عام": ("yearly", 1),
}
ADVERBS = {
	r"\bmensuel(le)?(ment)?\b|\bmonthly\b|\bmonatlich\b|شهريا": ("monthly", 1),
	r"\bannuel(le)?(ment)?\b|\bannually\b|\byearly\b|\bjahrlich\b|سنويا": ("yearly", 1),
	r"\btrimestriel(le)?(ment)?\b|\bquarterly\b|\bvierteljahrlich\b|\bquartalsweise\b|ربع سنوي": (
		"monthly",
		3,
	),
	r"\bsemestriel(le)?(ment)?\b|\bhalf-?yearly\b|\bhalbjahrlich\b|نصف سنوي": ("monthly", 6),
	r"\bhebdomadaire(ment)?\b|\bweekly\b|\bwochentlich\b|اسبوعيا": ("weekly", 1),
	r"\b(?:um|for|pour|d'|de)\s*(?:ein|one|a|un|une)\s+(?:weiteres\s+|further\s+|another\s+)?(?:jahr|year|an|annee)\b": (
		"yearly",
		1,
	),
}
EVERY = re.compile(
	r"(?:chaque|tous les|toutes les|par|every|each|per|jede[nrs]?|alle|pro|كل)\s+(\d{1,2}\s+)?"
	r"(jours?|semaines?|mois|ans|annees?|trimestres?|days?|weeks?|months?|years?|quarters?|tage?n?|wochen?|monate?n?|jahre?n?|quartale?|يوم|اسبوع|شهر|سنه|عام)\b"
)


def find_recurrence(doc: Document) -> dict | None:
	found = []
	for line in doc.lines:
		t = line.folded
		if NOT_RECURRING.search(t) and not COMMIT.search(t):
			continue
		if not COMMIT.search(t) and not re.search(r"\b(every|chaque|tous les|jede|alle|كل)\b", t):
			continue
		m = EVERY.search(t)
		if m:
			n = int(m.group(1)) if m.group(1) else 1
			unit = (
				re.sub(r"(s|n|en|e)$", "", m.group(2))
				if not re.match(r"[\u0600-\u06ff]", m.group(2))
				else m.group(2)
			)
			unit = {
				"ann": "annee",
				"anne": "annee",
				"monat": "monat",
				"mona": "monat",
				"quartal": "quartal",
				"jahr": "jahr",
				"tag": "tag",
				"woch": "woche",
			}.get(unit, unit)
			freq = UNITS.get(unit) or UNITS.get(m.group(2))
			if freq and (m.group(2) not in ("par",) or COMMIT.search(t)):
				found.append(((freq[0], freq[1] * n), line.index))
				continue
		if COMMIT.search(t):
			for rx, freq in ADVERBS.items():
				if re.search(rx, t):
					found.append((freq, line.index))
					break
	if not found:
		return None
	kinds = {f for f, _ in found}
	if len(kinds) > 1:
		return field(
			None,
			LOW,
			found[0][1],
			[{"freq": f, "interval": i} for f, i in sorted(kinds)],
			"several_recurrences",
		)
	(freq, interval), line = found[0]
	# Recurrence is only a proposal: the person confirms it (never more than medium).
	return field({"freq": freq, "interval": interval}, MEDIUM, line, [], "confirm")


# --- people, organisations, places, instructions -----------------------------------------------------------------

PERSON_LABEL = re.compile(
	r"^\s*(?:patient(?:e)?|nom du patient|patient name|pour|for|nom|name|eleve|enfant|beneficiaire|assure(?:e)?|"
	r"concerne|student|pupil|child|insured|schuler(?:in)?|kind|versicherte[rn]?|name des patienten|"
	r"المريض(?:ه)?|الاسم|الطالب(?:ه)?|المستفيد|المؤمن عليه|اسم المريض)\s*:\s*(.{3,80})$"
)
SALUTATION = re.compile(
	r"^\s*(?:(?:dear|cher|chere|chère|sehr geehrte[rs]?|liebe[rs]?|عزيزي|عزيزتي)\s+)?"
	r"(?:madame|monsieur|mme|m\.|mr\.?|mrs\.?|ms\.?|miss|herr|frau|السيد(?:ه)?)\s+(?!et\b|und\b)(.{3,60})$",
	re.I,
)
_NAME_WORD = r"[A-ZÀ-ÖØ-Þ][\w'’-]+"
# Particles inside a name ("Anne-Laure de Montmollin", "Marc von Allmen", "Luca d'Amico"): part of the name.
_NAME_PARTICLE = (
	r"(?:de la|de|du|des|von der|von|van der|van den|van|der|den|di|da|del|della|dos|le|la|al|el|ben|bin|ibn)"
)
PROFESSIONAL = re.compile(
	r"(?<!\w)(?i:dr|dre|dresse|drsse|docteur|doctoresse|doctor|prof|professeur|professor|me|maître|maitre|pd dr)"
	r"\.?\s+"
	r"(?i:(?:m[ée]d|med|dent|v[ée]t|vet|rer\.?\s*nat|phil)\.?\s+){0,3}"
	rf"({_NAME_WORD}(?:\s+(?:{_NAME_PARTICLE}\s+|d['’])?{_NAME_WORD}|\s+d['’]{_NAME_WORD}){{0,3}})"
)
# Words printed after a practitioner's name that are not part of it ("Dr Paul Exemple Médecin-dentiste SSO").
PRO_TITLE_WORDS = frozenset(
	"medecin medecin-dentiste dentiste orthodontiste chirurgien chirurgien-dentiste specialiste fmh sso ssd "
	"pediatre generaliste hygieniste md dmd zahnarzt zahnarztin facharzt dentist orthodontist".split()
)
PROFESSIONAL_AR = re.compile(r"(?:الدكتور(?:ه)?|د\.)\s*([\u0600-\u06ff]+(?:\s+[\u0600-\u06ff]+){0,2})")
ORGANISATION = re.compile(
	r"cabinet|clinique|hopital|polyclinique|centre (medical|dentaire|de sante|d'imagerie)|cabinet dentaire|ecole|college|lycee|"
	r"\bdentaire\b|\bdental\b|orthodontie|groupe medical|permanence|"
	r"mairie|commune|administration|service des|office (cantonal|de|du)|universite|creche|garderie|"
	r"praxis|klinik|spital|krankenhaus|schule|gymnasium|kindergarten|amt\b|gemeinde|universitat|zentrum|"
	r"clinic|hospital|practice|school|council|department|university|surgery|medical cent|"
	r"مستشفى|عياده|مركز|مدرسه|بلديه|وزاره|جامعه|مصلحه"
)
LOCATION_LABEL = re.compile(
	r"^\s*(?:lieu|adresse|endroit|salle|bureau|batiment|location|address|venue|room|place|where|ort|raum|zimmer|"
	r"treffpunkt|standort|المكان|العنوان|القاعه|الموقع)\s*:\s*(.{3,120})$"
)
STREET = re.compile(
	r"\b(?:rue|ruelle|avenue|chemin|route|rte|boulevard|bd|place|allee|quai|impasse|promenade|passage|sentier|"
	r"rampe|esplanade|faubourg|cours|montee|clos|strasse|weg|gasse|platz|ring|street|road|lane|drive|square|"
	r"شارع|طريق)\b"
	# Abbreviations end with a dot, so no word boundary follows them ("Av. de la Gare 1", "Ch. des Tines 3").
	r"|\b(?:av|ch|rte|bd|pl|st|str|rd|fbg|imp)\.(?=\s|\d|$)"
	# German compounds ("Bahnhofstrasse 5", "Kirchgasse 2", "Seestr. 10").
	r"|\b\w{3,}(?:strasse|str\.|gasse|weg|platz)(?=\s|\d|,|$)"
)
# A street line's postcode and town ("1260 Nyon", "CH-1260 Nyon"), up to what follows it on the same line (a phone
# number, an e-mail, a separator): "1260 Nyon · Tél. 022 361 45 78" gives "1260 Nyon".
POSTCODE_TOWN = re.compile(
	r"(?<![\d+])((?:[A-Z]{1,2}-)?\d{4,5}\s+[^\W\d][^\d|•·,;/()]*?)"
	r"(?=\s*(?:$|[|•·,;/()]|\s[-–]\s|\s{2,}|\b(?:T[ée]l|TEL|Fax|FAX|Phone|Telefon|E-?mail|www|Mobile|Natel)\b))"
)
POSTCODE_CITY = re.compile(r"^\s*(?:[a-z]{1,2}-)?\d{4,5}\s+[^\d\s][^\d]{1,40}$")
INSTRUCTION = re.compile(
	r"veuillez|merci de|priere de|n'oubliez pas|apporte[rz]|munissez|presente[rz]-vous|a jeun|arrive[rz]|annul|"
	r"en cas d'empechement|prevenir|please|bring|remember|arrive|fasting|cancel|do not eat|"
	r"bitte|mitbringen|nuchtern|erscheinen|absagen|verhinderung|melden sie|"
	r"يرجى|الرجاء|احضار|احضر|الحضور|صائم|الغاء|يجب"
)


# Name particles: not required to match an account ("Mia Testeur" is "Mia Al Testeur").
NAME_PARTICLES = frozenset("al el de du da di la le van von der den ben bin bint abu ibn mac mc st".split())
APPOINTMENTS_LABEL = re.compile(
	r"(vos |votre |prochains? |next |your |ihre? |nachste[nr]? )*(rendez-?vous|rdv|appointments?|termine?)\b|"
	r"مواعيد|موعدك|المواعيد القادمه"
)
NAME_LINE = re.compile(r"^[A-ZÀ-ÖØ-Þ\u0600-\u06ff][\w'\u0600-\u06ff-]+(?:[ ,]+[\w'\u0600-\u06ff-]+){1,3}$")


def name_tokens(name: str) -> list[str]:
	toks = [t for t in re.split(r"[\s,]+", naming.fold(name or "")) if t]
	return [t for t in toks if t not in NAME_PARTICLES and len(t) > 1]


def short_name(name: str) -> str:
	"""The given name for a title ("Mia Al Testeur" -> "Mia"); a single word stays as it is."""
	parts = (name or "").split()
	return parts[0] if parts else ""


def known_people_match(doc: Document, people: list[dict], within: list[int] | None = None) -> list[dict]:
	"""Accounts or configured names ({id?, name}) whose name words (particles aside, at least two) all appear as
	whole words together: within five lines, or in the given lines. A doctor's line never names the patient."""
	out = []
	for p in people:
		toks = name_tokens(p.get("name") or "")
		if len(toks) < 2:
			continue
		rx = [re.compile(r"(?<!\w)" + re.escape(t) + r"(?!\w)") for t in toks]
		idx = within if within is not None else range(len(doc.lines))
		for i in idx:
			span = doc.lines[i : i + (1 if within is not None else 5)]
			span = [
				ln for ln in span if not PROFESSIONAL.search(ln.text) and not PROFESSIONAL_AR.search(ln.text)
			]
			window = "\n".join(ln.folded for ln in span)
			if span and all(r.search(window) for r in rx):
				first = next(ln.index for ln in span if any(r.search(ln.folded) for r in rx))
				out.append({**({"id": p["id"]} if p.get("id") else {}), "name": p["name"], "line": first})
				break
	return out


def _unlabelled_name(doc: Document) -> tuple[str, int] | None:
	"""A patient's name printed alone just above "Vos prochains rendez-vous" (cards often have no label)."""
	for line in doc.lines:
		if not APPOINTMENTS_LABEL.search(line.folded):
			continue
		for j in (line.index - 1, line.index - 2):
			if j < 0:
				break
			cand = doc.lines[j]
			text = cand.text.strip(" :")
			if (
				NAME_LINE.match(text)
				and not re.search(r"\d", text)
				and not PROFESSIONAL.search(text)
				and not ORGANISATION.search(cand.folded)
				and not STREET.search(cand.folded)
				and not INSTRUCTION.search(cand.folded)
				and not APPOINTMENTS_LABEL.search(cand.folded)
				and 2 <= len(name_tokens(text)) <= 4
			):
				return naming.nice_case(text), j
		return None
	return None


def find_person(
	doc: Document, people: list[dict], hints: list[str] | None = None
) -> tuple[dict | None, dict | None]:
	"""(the person concerned, as named, matched account). `people` are the accounts that can use Agenda; `hints` the
	names the person configured ("Personnes dont le nom peut apparaître"): they help to name the person in a title,
	never to grant access. An account only when exactly one matches."""
	labelled = []
	for line in doc.lines:
		m = PERSON_LABEL.match(line.folded)
		if m:
			value = line.text.split(":", 1)[1] if ":" in line.text else line.text
			value = re.split(
				r",|;|\s(?:née?|nee?|geb\.?|born|d\.?o\.?b\.?|المولود(?:ه)?)\b|\d", value, maxsplit=1
			)[0].strip()
			if len(value) >= 3:
				labelled.append((value, line.index))
	salutations = []
	for line in doc.lines[:25]:
		m = SALUTATION.match(line.text)
		if m and not re.search(r"\d", m.group(1)):
			salutations.append((m.group(1).strip(" ,"), line.index))
	lines = [i for _, i in labelled] or None
	account = None
	matches: list[dict] = []
	if people:
		matches = known_people_match(doc, people, lines) if lines else []
		conf = HIGH
		if not matches:
			matches = known_people_match(doc, people)
			conf = MEDIUM
		ids = {m["id"] for m in matches}
		if len(ids) == 1:
			m = matches[0]
			account = field({"id": m["id"], "name": m["name"]}, conf, m["line"])
		elif len(ids) > 1:
			account = field(
				None, LOW, None, [{"id": m["id"], "name": m["name"]} for m in matches], "several_accounts"
			)
	name = None
	if len({naming.fold(n) for n, _ in labelled}) == 1:
		name = field(labelled[0][0], HIGH, labelled[0][1])
	elif len(labelled) > 1:
		name = field(None, LOW, labelled[0][1], [n for n, _ in labelled], "several_people")
	elif account and account["value"]:
		name = field(account["value"]["name"], account["confidence"], account["line"], [], "account")
	elif not (account and account["note"] == "several_accounts"):
		hinted = known_people_match(doc, [{"name": h} for h in hints or []])
		unlabelled = _unlabelled_name(doc)
		if len({naming.fold(h["name"]) for h in hinted}) == 1:
			name = field(hinted[0]["name"], HIGH, hinted[0]["line"], [], "known_person")
		elif len(hinted) > 1:
			name = field(None, LOW, hinted[0]["line"], [h["name"] for h in hinted], "several_people")
		elif unlabelled:
			name = field(unlabelled[0], MEDIUM, unlabelled[1], [], "unlabelled")
		elif len({naming.fold(n) for n, _ in salutations}) == 1:
			name = field(salutations[0][0], MEDIUM, salutations[0][1], [], "addressee")
	return name, account


def find_professional(doc: Document, near: list[int] | None = None) -> dict | None:
	"""The professional the appointment is with. A card names the practice's owner in its letterhead and the one
	who treats above the dates: the one closest above the first appointment (at most three lines) wins, the others
	stay as alternatives."""
	found = []
	for line in doc.lines:
		for m in PROFESSIONAL.finditer(line.text):
			prefix = line.text[m.start() : m.start(1)].strip()
			prefix = re.sub(r"\s+", " ", prefix)
			found.append((f"{prefix} {clean_professional(m.group(1))}".strip(), line.index))
		for m in PROFESSIONAL_AR.finditer(line.text):
			found.append((line.text[m.start() : m.end()].strip(), line.index))
	if not found:
		return None
	names = list(dict.fromkeys(n for n, _ in found))
	if len(names) == 1:
		return field(names[0], HIGH, found[0][1])
	if near:
		first = min(near)
		close = [(n, i) for n, i in found if 0 <= first - i <= 3]
		if close:
			n, i = max(close, key=lambda c: c[1])
			return field(n, HIGH, i, [x for x in names if x != n], "treating")
	return field(names[0], LOW, found[0][1], names[1:], "several_professionals")


def professional_above(doc: Document, line: int, stop: int) -> str | None:
	"""The professional named on the appointment's line or just above it (not above `stop`, the previous one)."""
	for j in range(line, max(stop, line - 3) - 1, -1):
		text = doc.lines[j].text
		m = PROFESSIONAL.search(text) or PROFESSIONAL_AR.search(text)
		if m:
			if m.re is PROFESSIONAL:
				prefix = re.sub(r"\s+", " ", text[m.start() : m.start(1)].strip())
				return f"{prefix} {clean_professional(m.group(1))}".strip()
			return text[m.start() : m.end()].strip()
	return None


CATEGORY_RX = naming.CATEGORY_RX
CATEGORY_TITLES = naming.CATEGORY_TITLES


def find_category(doc: Document) -> dict | None:
	"""The kind of appointment, from the practice's name and the lines at the top (letterhead, heading)."""
	top = doc.folded[:12]
	for key, rx in CATEGORY_RX:
		hits = [i for i, t in enumerate(top) if rx.search(t)]
		if hits:
			return field(key, HIGH if ORGANISATION.search(top[hits[0]]) or hits[0] <= 2 else MEDIUM, hits[0])
	for key, rx in CATEGORY_RX:
		hits = [i for i, t in enumerate(doc.folded) if rx.search(t)]
		if hits:
			return field(key, MEDIUM, hits[0])
	return None


def category_title(key: str | None, lang: str) -> str | None:
	t = CATEGORY_TITLES.get(key or "")
	return (t.get(lang) or t["en"]) if t else None


def find_organisation(doc: Document) -> dict | None:
	for line in doc.lines[:20]:
		if (
			ORGANISATION.search(line.folded)
			and len(line.text) <= 80
			and not INSTRUCTION.search(line.folded)
			and not PROFESSIONAL.search(line.text)
		):
			if not re.search(r"\d{4,}", line.text):
				return field(line.text, MEDIUM, line.index)
	issuer = find_issuer(doc)
	return issuer


def find_issuer(doc: Document) -> dict | None:
	name = naming.find_issuer(doc.texts, doc.folded, {})
	if name:
		return field(name, MEDIUM, None)
	if doc.layout:
		try:
			from cloudy_core.docintel import titles

			parts = titles.title_parts(doc.layout)
			if parts.get("org"):
				return field(parts["org"], LOW, None, [], "letterhead")
		except Exception:  # a layout the title engine cannot read: no issuer rather than a failure
			pass
	return None


def find_location(doc: Document, near: int | None = None) -> dict | None:
	labelled = []
	for line in doc.lines:
		m = LOCATION_LABEL.match(line.folded)
		if m:
			value = line.text.split(":", 1)[1].strip() if ":" in line.text else line.text
			nxt = doc.lines[line.index + 1] if line.index + 1 < len(doc.lines) else None
			if nxt and POSTCODE_CITY.match(nxt.folded):
				value = f"{value}, {nxt.text}"
			labelled.append((value, line.index))
	if len(labelled) == 1:
		return field(labelled[0][0][:255], HIGH, labelled[0][1])
	if len(labelled) > 1:
		return field(
			labelled[0][0][:255], LOW, labelled[0][1], [v for v, _ in labelled[1:]], "several_places"
		)
	addresses = [a for a in (street_address(doc, line) for line in doc.lines) if a]
	if not addresses:
		return None
	# A letter's recipient: the address printed under "Madame …" / "Herr …" is where the reader lives, not where
	# the appointment is. Left out when another address remains.
	theirs = [a for a in addresses if not _addressee_address(doc, a[1])]
	addresses = theirs or addresses
	# A letterhead: the address under the practice's or the practitioner's name.
	headed = [a for a in addresses if _under_letterhead(doc, a[1])]
	if len(headed) == 1:
		addresses = headed
	if len(addresses) == 1:
		# A practice's letterhead: its name a few lines above its only address is where the appointment is.
		value, i = addresses[0]
		org = next(
			(
				doc.lines[j]
				for j in range(i - 1, max(-1, i - 4), -1)
				if ORGANISATION.search(doc.lines[j].folded)
				and not re.search(r"\d", doc.lines[j].text)
				and len(doc.lines[j].text) <= 80
			),
			None,
		)
		if org:
			return field(
				f"{naming.nice_case(org.text)}, {value}"[:255], MEDIUM, i, [value], "practice_address"
			)
	if near is not None:
		close = [a for a in addresses if abs(a[1] - near) <= 4]
		if len(close) == 1:
			return field(
				close[0][0][:255],
				MEDIUM,
				close[0][1],
				[a for a, _ in addresses if a != close[0][0]][:3],
				"near_time",
			)
	if len(addresses) == 1:
		return field(addresses[0][0][:255], LOW, addresses[0][1], [], "only_address")
	return field(None, LOW, None, [a for a, _ in addresses][:4], "several_addresses")


ADDRESSEE = re.compile(
	r"^\s*(madame|monsieur|mme|mlle|m\.|mr\.?|mrs\.?|ms\.?|miss|frau|herr|famille|familie|family|السيد(?:ه)?)\s"
)


def _addressee_address(doc: Document, line: int) -> bool:
	return any(j >= 0 and ADDRESSEE.match(doc.lines[j].folded) for j in (line - 1, line - 2))


def _under_letterhead(doc: Document, line: int) -> bool:
	return any(
		ORGANISATION.search(doc.lines[j].folded) or PROFESSIONAL.search(doc.lines[j].text)
		for j in range(line - 1, max(-1, line - 4), -1)
	)


def _postcode_town(text: str) -> str | None:
	m = POSTCODE_TOWN.search(text)
	if not m or len(m.group(1)) > 50:
		return None
	return m.group(1).strip(" -–")


def street_address(doc: Document, line) -> tuple[str, int] | None:
	"""A street with its number, and its postcode and town on the same line or on one of the next two (a phone,
	a name or a second street line may sit in between on a letterhead). What follows the town on its line (phone,
	e-mail) is left out. ("Grand-Rue 12" / "1260 Nyon · Tél. 022…" -> "Grand-Rue 12, 1260 Nyon")."""
	if not (STREET.search(line.folded) and re.search(r"\d", line.text) and len(line.text) <= 120):
		return None
	text = line.text.strip()
	town = _postcode_town(text)
	if town:
		street = text[: text.find(town)].strip(" ,-–·•|")
		if not re.search(r"\d", street):
			return None  # the digits were only the postcode: no street number
		return f"{street}, {town}", line.index
	street = re.split(r"\s+(?:[|•·]|[-–])\s+|\s{2,}|\b(?:T[ée]l|Fax|E-?mail)\b", text)[0].strip(" ,")
	for j in (line.index + 1, line.index + 2):
		if j >= len(doc.lines):
			break
		nxt = doc.lines[j]
		town = _postcode_town(nxt.text.strip())
		if town and nxt.text.strip().startswith(town):
			return f"{street}, {town}", line.index
		if STREET.search(nxt.folded) and re.search(r"\d", nxt.text):
			break  # another street: this one has no town of its own
	return None


def clean_professional(name: str) -> str:
	"""A practitioner's name without the titles printed after it."""
	words = name.split()
	while len(words) > 1 and naming.fold(words[-1]).strip(".,") in PRO_TITLE_WORDS:
		words.pop()
	return " ".join(words)


def find_instructions(doc: Document, limit: int = 4) -> dict | None:
	out = []
	for line in doc.lines:
		if INSTRUCTION.search(line.folded) and len(line.text) >= 12:
			if naming.SENSITIVE.search(line.text):
				continue  # account numbers, IBANs, references: never copied into a record
			out.append(line.text)
		if len(out) >= limit:
			break
	return field(out, MEDIUM, None) if out else None


def subject_line(doc: Document) -> dict | None:
	for line in doc.lines[:40]:
		m = re.match(
			r"^\s*(?:objet|concerne|motif|betreff|grund|subject|re|reason|purpose|الموضوع|سبب الزياره)\s*:\s*(.{3,100})$",
			line.folded,
		)
		if m:
			value = line.text.split(":", 1)[1].strip(" .") if ":" in line.text else line.text
			return field(value[:140], HIGH, line.index)
	return None


def heading(doc: Document) -> dict | None:
	if not doc.layout:
		return None
	try:
		from cloudy_core.docintel import titles

		parts = titles.title_parts(doc.layout)
	except Exception:  # an unusual layout: no heading rather than a failure
		return None
	h = parts.get("subject") or parts.get("heading")
	return field(h[:140], MEDIUM, None) if h else None
