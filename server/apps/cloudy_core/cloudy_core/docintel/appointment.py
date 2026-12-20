"""Appointment extraction for Agenda (D-192, D-195): what, when, where, with whom, for whom, and what to bring.

The date is the one the document says the appointment is on (labelled, or written with a time), never the letter's
own date, a birth date or a payment deadline. Several appointments in one document are all returned as items, each
with its own date and time (and its professional or place when the document names one per appointment); the main
fields are then left uncertain for the person to choose.

`auto` says which items are clear enough to be created without a review (D-195): a date and a start time read with
certainty, not in the past, a title, and nobody ambiguous. `assignee` is the account the document names, when exactly
one account that can use Agenda matches and it is not the person scanning. The server checks eligibility again when
it creates the appointments; a name alone never grants access.
"""

from __future__ import annotations

import datetime as dt
import re

from cloudy_core.docintel import fields as F
from cloudy_core.docintel.document import Document

GENERIC_HEADINGS = re.compile(
	r"^(convocation|rendez-?vous|rappel( de rendez-vous)?|carte de rendez-vous|appointment( card| reminder)?|"
	r"reminder|termin(bestatigung|erinnerung|karte)?|einladung|invitation|confirmation|bestatigung|"
	r"موعد|تذكير بموعد|بطاقه موعد|دعوه)\b"
)
SKIP_ROLES = {"birth", "due", "renewal", "invoice", "period"}


def _time_for(
	doc: Document, times: list[F.TimeHit], hit: F.DateHit, dates: list[F.DateHit]
) -> F.TimeHit | None:
	same = [t for t in times if t.line == hit.line]
	if same:
		after = [t for t in same if t.pos >= hit.end]
		return (after or same)[0]
	for delta in (1, -1, 2):
		i = hit.line + delta
		if 0 <= i < len(doc.lines) and not any(d.line == i for d in dates):
			near = [t for t in times if t.line == i]
			if near:
				return near[0]
	return None


def extract(
	doc: Document,
	today: dt.date,
	people: list[dict],
	hints: list[str] | None = None,
	me: str | None = None,
	lang: str = "en",
) -> dict:
	dates = F.find_dates(doc, today)
	times = F.find_times(doc)
	cands = []
	for d in dates:
		if d.role in SKIP_ROLES:
			continue
		t = _time_for(doc, times, d, dates)
		if d.role == "document" and t is None:
			continue  # the letter's own date ("Genève, le 3 mars 2027")
		score = (3 if d.role == "appointment" else 0) + (2 if t else 0)
		if d.role == "plain" and t is None:
			score -= 1
		cands.append((score, d, t))
	out: dict = {
		"title": None,
		"purpose": None,
		"date": None,
		"start": None,
		"end": None,
		"location": None,
		"organisation": None,
		"professional": None,
		"person_name": None,
		"person_account": None,
		"instructions": None,
		"items": [],
		"auto": None,
	}
	if cands:
		top = max(c[0] for c in cands)
		best = [c for c in cands if c[0] == top] if top > 0 else [c for c in cands if c[0] >= 0]
	else:
		best = []
	if best:
		distinct = {}
		for _, d, t in sorted(best, key=lambda c: (c[1].date, c[2].start if c[2] else "")):
			distinct.setdefault((d.date, t.start if t else None), (d, t))
		items = []
		for (day, start), (d, t) in distinct.items():
			conf = d.confidence if t is None else F.lower(d.confidence, t.confidence)
			note = d.note
			if day < today:
				conf, note = F.LOW, "in_past"
			items.append(
				{
					"date": F.field(
						day.isoformat(),
						conf,
						d.line,
						[d.alternative.isoformat()] if d.alternative else [],
						note,
					),
					"start": F.field(start, t.confidence, t.line, [], t.note) if t else None,
					"end": F.field(t.end, t.confidence, t.line) if t and t.end else None,
					"professional": None,
					"location": None,
				}
			)
		out["items"] = items
		if len(items) == 1:
			out["date"], out["start"], out["end"] = items[0]["date"], items[0]["start"], items[0]["end"]
		else:
			first = items[0]
			out["date"] = F.field(
				None, F.LOW, first["date"]["line"], [i["date"]["value"] for i in items], "several_dates"
			)
			starts = sorted({i["start"]["value"] for i in items if i["start"]})
			if len(starts) == 1 and len({i["date"]["value"] for i in items}) > 1:
				out["start"] = F.field(
					starts[0], F.MEDIUM, first["start"]["line"] if first["start"] else None
				)
	elif times and not cands:
		# A time without any date: kept, marked, never completed with a date.
		t = times[0]
		out["start"] = F.field(t.start, F.LOW, t.line, [], "no_date")
		if t.end:
			out["end"] = F.field(t.end, F.LOW, t.line)
	near = out["date"]["line"] if out["date"] and out["date"]["line"] is not None else None
	item_lines = [i["date"]["line"] for i in out["items"] if i["date"]["line"] is not None]
	out["location"] = F.find_location(doc, near)
	out["professional"] = F.find_professional(doc, item_lines)
	out["organisation"] = F.find_organisation(doc)
	out["person_name"], out["person_account"] = F.find_person(doc, people, hints)
	out["instructions"] = F.find_instructions(doc)
	out["purpose"] = F.subject_line(doc)
	_per_item(doc, out)
	who = _who(out, people, me, hints)
	out["title"] = _title(doc, out, who, lang)
	return out


def _per_item(doc: Document, out: dict) -> None:
	"""Several appointments with different professionals or places: each item keeps its own."""
	items = out["items"]
	if len(items) < 2:
		return
	pros, places = [], []
	prev = -1
	for it in items:
		line = it["date"]["line"]
		pros.append(F.professional_above(doc, line, prev + 1) if line is not None else None)
		places.append(_place_near(doc, line, prev + 1) if line is not None else None)
		prev = line if line is not None else prev
	if len({p for p in pros if p}) > 1:
		for it, p in zip(items, pros, strict=True):
			it["professional"] = F.field(p, F.HIGH, it["date"]["line"]) if p else None
	if len({p for p in places if p}) > 1:
		for it, p in zip(items, places, strict=True):
			it["location"] = F.field(p, F.MEDIUM, it["date"]["line"]) if p else None


def _place_near(doc: Document, line: int, stop: int) -> str | None:
	"""A place labelled on the appointment's line or within two lines above ("Lieu : Site de Morges")."""
	for j in range(line, max(stop, line - 2) - 1, -1):
		m = F.LOCATION_LABEL.match(doc.lines[j].folded)
		if m:
			text = doc.lines[j].text
			return (text.split(":", 1)[1].strip() if ":" in text else text)[:255]
	return None


def _who(out: dict, people: list[dict], me: str | None, hints: list[str] | None) -> str | None:
	"""The name for the title: the concerned person's given name when known (an account or a configured name),
	the name as printed otherwise, nobody when it is the person scanning."""
	acc = (out["person_account"] or {}).get("value")
	if acc:
		return None if acc["id"] == me else F.short_name(acc["name"])
	name = (out["person_name"] or {}).get("value")
	if not name:
		return None
	mine = next((p["name"] for p in people if p.get("id") == me), None)
	if mine and F.name_tokens(mine) and set(F.name_tokens(mine)) <= set(F.name_tokens(name)):
		return None
	note = (out["person_name"] or {}).get("note")
	if note == "addressee":
		return None  # "Dear Mr Sample": usually the reader, and only a surname
	if note == "known_person":
		return F.short_name(name)
	return name


def auto(appt: dict, classification: dict, me: str | None) -> dict | None:
	"""Which items can be created at once (D-195). Anything unclear goes to the person's review."""
	items = appt["items"]
	if not items:
		return None
	kind_ok = classification.get("kind") == "appointment" or (
		classification.get("destination") == "agenda" and classification.get("confidence") == F.HIGH
	)
	title = appt["title"]
	title_ok = bool(title and title["value"] and title["confidence"] != F.LOW)
	acc, name = appt["person_account"] or {}, appt["person_name"] or {}
	unclear_person = acc.get("note") == "several_accounts" or name.get("note") == "several_people"

	def clear(it: dict) -> bool:
		d, t = it["date"], it["start"]
		return (
			d["confidence"] == F.HIGH
			and not d["note"]
			and not d["alternatives"]
			and t is not None
			and t["value"] is not None
			and t["confidence"] == F.HIGH
			and not t["note"]
		)

	ok = kind_ok and title_ok and not unclear_person
	ready = [i for i, it in enumerate(items) if ok and clear(it)]
	assignee = None
	if acc.get("value") and acc["value"]["id"] != me and acc.get("confidence") in (F.HIGH, F.MEDIUM):
		assignee = acc["value"]
	return {"ready": ready, "review": [i for i in range(len(items)) if i not in ready], "assignee": assignee}


def _title(doc: Document, out: dict, who: str | None, lang: str) -> dict | None:
	"""What the appointment is: its written purpose, else its kind ("Rendez-vous chez le dentiste"), else the heading or the
	practice; followed by the concerned person's name when it is someone else ("… - Mia")."""
	base = None
	pro = out["professional"] or out["organisation"]
	category = F.find_category(doc)
	if out["purpose"] and out["purpose"]["value"]:
		base = F.field(out["purpose"]["value"], F.HIGH, out["purpose"]["line"])
	elif category and (label := F.category_title(category["value"], lang)):
		base = F.field(label, category["confidence"], category["line"], [], "category")
	else:
		head = F.heading(doc)
		if head and head["value"] and not GENERIC_HEADINGS.match(F.naming.fold(head["value"]).strip()):
			base = head
		elif pro and pro["value"]:
			base = F.field(pro["value"][:140], F.MEDIUM if pro["confidence"] != F.LOW else F.LOW, pro["line"])
	if base is None:
		return None
	if who and F.naming.fold(who) not in F.naming.fold(base["value"]):
		base = {**base, "value": f"{base['value']} - {who}"[:140]}
	return base
