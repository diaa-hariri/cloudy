# ruff: noqa: RUF001, E741
# (Arabic letters are content, not look-alikes; the rules are kept as validated in the Cloudy Scan Bridge.)
"""Cases of title-based naming (synthetic layouts only), from the Cloudy Scan Bridge."""

import datetime as dt

from cloudy_drive.scannaming import naming as n

AT = dt.datetime(2026, 12, 17, 22, 40, 5)
ok = True


def L(*rows, h=842.0):
	"""rows: (y, x, size, text)"""
	return {"w": 595.0, "h": h, "lines": [{"t": t, "x": x, "y": y, "w": 200, "s": s} for y, x, s, t in rows]}


def para(
	y0, n_lines, x=60, s=8.0, text="Lorem ipsum dolor sit amet consectetur adipiscing elit sed do eiusmod"
):
	return [(y0 + 12 * i, x, s, text) for i in range(n_lines)]


def run(label, pages, want, conf=None):
	global ok
	layout = {"pages": pages}
	text = "\f".join("\n".join(l["t"] for l in p["lines"]) for p in pages)
	got = n.name_for(text, AT, conf or {}, layout)[0]
	good = got == want
	ok &= good
	print(("PASS " if good else "FAIL ") + label + ("" if good else f": got {got!r}, want {want!r}"))


slip = L(
	(20, 200, 16, "Facture QR"),
	(130, 20, 9, "Récépissé"),
	(130, 190, 9, "Section paiement"),
	(150, 20, 6, "Compte / Payable à"),
	(240, 20, 6, "Payable par"),
	(260, 20, 6, "Monnaie Montant"),
)
# 1 unfamiliar letter: organisation line, subject, spaced heading; payment slip page ignored
run(
	"letter: org + subject + heading, slip ignored",
	[
		L(
			(40, 60, 9, "Office cantonal de l'énergie"),
			(52, 60, 6, "Rue des Exemples 1"),
			(64, 60, 6, "1200 Genève"),
			(180, 320, 6, "M. Paul Fictif"),
			(190, 320, 6, "Chemin Inconnu 2"),
			(230, 320, 8, "Genève, le 3 décembre 2026"),
			(290, 60, 9.4, "Subvention pour panneaux solaires"),
			(320, 60, 8.6, "Concerne : Programme Bâtiments 2027"),
			(350, 60, 8.5, "Madame, Monsieur,"),
			*para(372, 10),
		),
		slip,
	],
	"Office cantonal de l'énergie - Programme Bâtiments 2027 - Subvention pour panneaux solaires.pdf",
)
# 2 a manual: repeated product header, large heading on each page = two documents in one batch
run(
	"running header + second document",
	[
		L((70, 47, 10, "Acme Router X200"), (105, 47, 17, "Quick Start Guide"), *para(150, 20)),
		L((70, 47, 10, "Acme Router X200"), (105, 47, 18, "Safety Information"), *para(150, 20)),
	],
	"Acme Router X200 - Quick Start Guide et Safety Information.pdf",
)
# 3 only body text: no title -> timestamp
run("body text only -> fallback", [L(*para(60, 30))], None)
# 4 noise only: an OCR-garbled large letterhead line inside a block, a barcode read as Arabic -> fallback
run(
	"noisy letterhead and barcode noise -> fallback",
	[
		L(
			(10, 460, 12, "ااا الا"),
			(134, 67, 6, "AFX"),
			(141, 67, 17, "Dizection de 1a perception"),
			(154, 67, 6, "Service du recouvrement"),
			*para(300, 25),
		)
	],
	None,
)
# 5 a subject with an account number is dropped; the heading alone remains
run(
	"sensitive subject dropped",
	[
		L(
			(120, 60, 14, "Changement d'adresse"),
			(300, 60, 8.6, "Objet : compte CH93 0076 2011 6238 5295 7"),
			*para(330, 15),
		)
	],
	"Changement d'adresse.pdf",
)
# 6 a specific category keeps its own name even when a heading exists
run(
	"invoice keeps category name",
	[
		L(
			(40, 60, 12, "Swisscom (Suisse) SA"),
			(120, 60, 18, "Facture"),
			(150, 60, 8, "Date de facture: 05.12.2026"),
			(165, 60, 8, "Total à payer CHF 45.00"),
			*para(200, 10),
		)
	],
	"Facture - Swisscom - 2026-12.pdf",
)
# 7 a date is appended to a title without a year; a labelled date only
run(
	"title + document date",
	[L((60, 60, 16, "Procès-verbal de l'assemblée"), (100, 60, 8, "Date : 12.11.2026"), *para(130, 20))],
	"Procès-verbal de l'assemblée - 2026-11-12.pdf",
)
# 8 titles can be switched off
run("titles off -> fallback", [L((60, 60, 16, "Quick Start Guide"), *para(130, 20))], None, {"titles": False})
