# ruff: noqa: RUF001
"""Obligation extraction for Tempo (D-192): who asks for what, how much, by when, and whether it repeats.

The invoice date and the payment deadline are told apart by their labels; a due date is computed only from written
payment terms ("payable within 30 days"). The amount is the outstanding one, never a subtotal, a tax or an amount
already paid. Recurrence comes only from explicit wording ("renews every year", "monthly direct debit"), never from a
monthly invoice, and is always left for the person to confirm. Nothing is ever marked paid.
"""

from __future__ import annotations

import datetime as dt
import re

from cloudy_core.docintel import fields as F
from cloudy_core.docintel import naming
from cloudy_core.docintel.document import Document

TYPES = (
	(
		"payment_reminder",
		r"\brappel\b|relance|mise en demeure|sommation|mahnung|zahlungserinnerung|payment reminder|overdue|past due|"
		r"final notice|تذكير بالدفع|انذار",
	),
	(
		"domain_renewal",
		r"nom de domaine|domain name|\bdomaine?\b.*(renouvel|expir|renew)|(renouvel|expir|renew).*\bdomaine?\b|registrar|whois",
	),
	(
		"hosting_renewal",
		r"hebergement|hosting|webhosting|serveur (virtuel|dedie)|\bvps\b|\bserver\b.*(renew|expir)|استضافه",
	),
	("insurance", r"assurance|versicherung|insurance|police n|policy (no|number)|تامين"),
	(
		"subscription",
		r"abonnement|subscription|\babo\b|membership|adhesion|cotisation|mitgliedschaft|اشتراك|عضويه",
	),
	("invoice", r"\bfacture\b|\brechnung\b|\binvoice\b|\bbill\b|فاتوره|decompte|abrechnung"),
	(
		"receipt",
		r"\brecu\b|quittance|quittung|\breceipt\b|ticket de caisse|kassenbon|kassenzettel|paid in full|bezahlt am|"
		r"paye le|\bpaye (par |en )?(carte|cash|especes|twint)|bar bezahlt|card payment|ايصال",
	),
)
TYPE_RX = [(k, re.compile(p)) for k, p in TYPES]
LABELS = {
	"payment_reminder": {"en": "Payment reminder", "fr": "Rappel de paiement", "ar": "تذكير بالدفع"},
	"domain_renewal": {"en": "Domain renewal", "fr": "Renouvellement de domaine", "ar": "تجديد النطاق"},
	"hosting_renewal": {
		"en": "Hosting renewal",
		"fr": "Renouvellement d’hébergement",
		"ar": "تجديد الاستضافة",
	},
	"insurance": {"en": "Insurance", "fr": "Assurance", "ar": "تأمين"},
	"subscription": {"en": "Subscription", "fr": "Abonnement", "ar": "اشتراك"},
	"invoice": {"en": "Invoice", "fr": "Facture", "ar": "فاتورة"},
	"receipt": {"en": "Receipt", "fr": "Reçu", "ar": "إيصال"},
}
TERMS = re.compile(
	r"(?:payable|zahlbar|due|a payer|payment|paiement|zahlung|net|يستحق|الدفع)\s+(?:dans (?:les|un delai de)|sous|innert|"
	r"innerhalb(?: von)?|within|in|net|a|خلال)?\s*(\d{1,3})\s*(?:jours|days|tagen|tage|tg|يوم|ايام)"
)
IMMEDIATE = re.compile(
	r"des reception|immediatement|a reception|sofort|umgehend|upon receipt|immediately|on receipt|فورا|عند الاستلام"
)
DOMAIN = re.compile(
	r"(?<![\w@.-])((?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+(?:ch|li|com|net|org|de|fr|at|be|it|es|nl|eu|io|info|swiss|app|dev|uk|co\.uk))(?![\w.-])"
)


def doc_type(doc: Document) -> dict | None:
	text = "\n".join(doc.folded)
	top = "\n".join(doc.folded[:15])
	scores = {}
	for key, rx in TYPE_RX:
		n = len(rx.findall(text)) + 2 * len(rx.findall(top))
		if n:
			scores[key] = n
	if not scores:
		return None
	# A reminder or a renewal is also an invoice: the more specific kind wins when it is present.
	for key in ("payment_reminder", "domain_renewal", "hosting_renewal"):
		if key in scores and scores[key] >= 2:
			return F.field(key, F.HIGH if scores[key] >= 3 else F.MEDIUM)
	best = sorted(scores.items(), key=lambda x: -x[1])
	conf = F.HIGH if len(best) == 1 or best[0][1] >= best[1][1] + 2 else F.MEDIUM
	return F.field(best[0][0], conf, None, [k for k, _ in best[1:3]])


def _by_role(hits: list[F.DateHit], role: str, today: dt.date) -> dict | None:
	sel = [h for h in hits if h.role == role]
	if not sel:
		return None
	values = sorted({h.date for h in sel})
	if len(values) == 1:
		h = sel[0]
		return F.field(
			values[0].isoformat(),
			h.confidence,
			h.line,
			[h.alternative.isoformat()] if h.alternative else [],
			h.note,
		)
	return F.field(None, F.LOW, sel[0].line, [v.isoformat() for v in values], "several_dates")


def extract(doc: Document, today: dt.date, lang: str = "en") -> dict:
	kind = doc_type(doc)
	dates = F.find_dates(doc, today)
	invoice_date = _by_role(dates, "invoice", today)
	if not invoice_date and kind and kind["value"] in ("invoice", "payment_reminder", "receipt"):
		docs = _by_role(dates, "document", today)
		if docs and docs["value"]:
			invoice_date = F.field(docs["value"], F.MEDIUM, docs["line"], docs["alternatives"], docs["note"])
	due = _by_role(dates, "due", today)
	text = "\n".join(doc.folded)
	if not due or not due["value"]:
		m = TERMS.search(text)
		if m and invoice_date and invoice_date["value"]:
			days = int(m.group(1))
			if 0 < days <= 180:
				d = dt.date.fromisoformat(invoice_date["value"]) + dt.timedelta(days=days)
				due = F.field(d.isoformat(), F.MEDIUM, None, [], "computed_from_terms")
		elif IMMEDIATE.search(text) and not due:
			due = F.field(None, F.LOW, None, [], "immediately")
	renewal = _by_role(dates, "renewal", today)
	amounts = F.find_amounts(doc)
	amount, currency = F.pick_amount(doc, amounts)
	issuer = F.find_issuer(doc)
	recurrence = F.find_recurrence(doc)
	domain = None
	if kind and kind["value"] == "domain_renewal":
		found = []
		for line in doc.lines:
			if "@" in line.text or "www." in line.folded or "http" in line.folded:
				continue
			for m in DOMAIN.finditer(line.folded):
				found.append((m.group(1), line.index))
		names = list(dict.fromkeys(n for n, _ in found))
		if len(names) == 1:
			domain = F.field(names[0], F.HIGH, found[0][1])
		elif names:
			domain = F.field(None, F.LOW, None, names, "several_domains")
	out = {
		"document_type": kind,
		"issuer": issuer,
		"amount": amount,
		"currency": currency,
		"invoice_date": invoice_date,
		"due_date": due,
		"renewal_date": renewal,
		"recurrence": recurrence,
		"domain": domain,
		"instructions": F.find_instructions(doc),
		"paid_note": None,
		"items": [],
	}
	if kind and kind["value"] == "receipt":
		out["paid_note"] = F.field(
			True, F.MEDIUM, None, [], "already_paid"
		)  # shown; never marks anything paid
	# Several deadlines with their own amounts (instalments): offered as items, never created silently.
	due_hits = [h for h in dates if h.role == "due"]
	if len({h.date for h in due_hits}) > 1:
		for h in sorted(due_hits, key=lambda h: h.date):
			line_amounts = [a for a in amounts if a.line == h.line]
			out["items"].append(
				{
					"due_date": F.field(h.date.isoformat(), h.confidence, h.line),
					"amount": F.field(line_amounts[0].value, F.MEDIUM, h.line)
					if len(line_amounts) == 1
					else None,
				}
			)
	out["suggested_due"] = _suggested_due(out)
	out["title"] = _title(doc, out, lang)
	return out


def _suggested_due(out: dict) -> dict | None:
	"""The date the reminder is about: the payment deadline, else the renewal date for renewals and policies."""
	if out["due_date"] and out["due_date"]["value"]:
		return F.field(
			out["due_date"]["value"],
			out["due_date"]["confidence"],
			out["due_date"]["line"],
			[],
			"payment_deadline",
		)
	kind = (out["document_type"] or {}).get("value")
	if (
		out["renewal_date"]
		and out["renewal_date"]["value"]
		and kind in ("domain_renewal", "hosting_renewal", "subscription", "insurance", None)
	):
		return F.field(
			out["renewal_date"]["value"],
			F.lower(out["renewal_date"]["confidence"], F.MEDIUM),
			out["renewal_date"]["line"],
			[],
			"renewal_date",
		)
	return None


def _title(doc: Document, out: dict, lang: str) -> dict | None:
	subject = F.subject_line(doc)
	kind = (out["document_type"] or {}).get("value")
	label = LABELS.get(kind, {}).get(lang if lang in ("en", "fr", "ar") else "en") if kind else None
	issuer = (out["issuer"] or {}).get("value")
	if kind == "domain_renewal" and out["domain"] and out["domain"]["value"]:
		return F.field(f"{label} – {out['domain']['value']}", F.MEDIUM)
	if issuer and label:
		return F.field(f"{issuer} – {label}"[:140], F.MEDIUM)
	if subject and subject["value"]:
		return subject
	if issuer:
		return F.field(issuer[:140], F.LOW)
	if label:
		return F.field(label, F.LOW)
	return None


def safe_text(value: str) -> str | None:
	"""Text that may be copied into a record: no account numbers, IBANs or references."""
	return naming.safe(value)
