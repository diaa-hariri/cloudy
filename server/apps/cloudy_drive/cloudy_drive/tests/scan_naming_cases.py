# ruff: noqa: RUF001
# (Arabic letters are content, not look-alikes; the rules are kept as validated in the Cloudy Scan Bridge.)
"""Cases of the scanned-document naming engine (synthetic text only), from the Cloudy Scan Bridge."""

import datetime as dt

from cloudy_drive.scannaming import naming as n

AT = dt.datetime(2026, 12, 17, 22, 40, 5)
ok = True


def check(label, got, want):
	global ok
	good = got == want
	ok &= good
	print(("PASS " if good else "FAIL ") + label + ("" if good else f": got {got!r}, want {want!r}"))


# 1 MRZ with a wrong check digit (birth and expiry): no name from it, the type stays certain
bad = "PASSEPORT / PASSPORT\nP<FRATESTEUR<<MARIE<<<<<<<<<<<<<<<<<<<<<<<<<<\n23AB456788FRA8507221F3307210<<<<<<<<<<<<<<06\n"
check("bad MRZ check digits -> no person", n.name_for(bad, AT)[0], "Passeport - Scan 2026-12-17 22-40-05.pdf")
# 2 two types equally plausible -> timestamp
mixed = "Facture\nRelevé de compte\nAccount statement\nInvoice\nTotal à payer CHF 10\nSolde final CHF 20\n"
check("ambiguous type -> fallback", n.name_for(mixed, AT)[0], None)
# 3 too little text -> fallback
check("no text -> fallback", n.name_for("  \f ", AT)[0], None)
# 4 sensitive identifiers never become name parts
for s in [
	"CH93 0076 2011 6238 5295 7",
	"756.1234.5678.97",
	"S0A12B34C",
	"C4X7R2L9P",
	"+41 79 123 45 67",
	"jean@example.ch",
	"4471202612",
]:
	check(f"sensitive component dropped: {s}", n.safe(s), None)
check("ordinary component kept", n.safe("Swisscom"), "Swisscom")
check("bidi/format characters stripped", n.safe("\u200fمدرسة النور\u200e"), "مدرسة النور")
# 5 invoice without a recognisable issuer -> label + scan time (no invented company)
check(
	"invoice, unknown issuer",
	n.name_for(
		"FACTURE\nDate de facture: 05.12.2026\nTotal à payer CHF 45.00\nPayable jusqu'au 04.01.2027\n", AT
	)[0],
	"Facture - Scan 2026-12-17 22-40-05.pdf",
)
# 6 two different labelled document dates -> no date (salary statement keeps its period only when unique)
check(
	"ambiguous period -> type only",
	n.name_for("Fiche de salaire\nMois: octobre 2026\nMois: novembre 2026\nSalaire brut CHF 5000\n", AT)[0],
	"Fiche de salaire - Scan 2026-12-17 22-40-05.pdf",
)
# 7 birth and expiry dates are never document dates
check(
	"birth/expiry excluded",
	n.pick_date(
		n.find_dates(["date de naissance 15.03.1990", "valable jusqu'au 14.03.2032"]), AT.date(), "day"
	),
	None,
)
# 8 two configured people on one page -> no person
two = "Carte d'identité\nNom: EXEMPLE Prénom: SAMIR\nNom: MODELE Prénom: LEA\n"
check(
	"two known people -> no person",
	n.name_for(two, AT, {"known_people": ["Samir Exemple", "Léa Modèle"]})[0],
	"Carte d'identité - Scan 2026-12-17 22-40-05.pdf",
)
# 9 Arabic name from known_people, Unicode kept
check(
	"Arabic known person",
	n.name_for("بطاقة الهوية\nالاسم: أحمد مثال\n", AT, {"known_people": ["أحمد مثال"]})[0],
	"Carte d'identité - أحمد مثال.pdf",
)
# 10 labels in the person's language; the document's own words stay as printed
check("English label", n.name_for(bad, AT, lang="en")[0], "Passport - Scan 2026-12-17 22-40-05.pdf")
check(
	"Arabic label",
	n.name_for("بطاقة الهوية\nالاسم: أحمد مثال\n", AT, {"known_people": ["أحمد مثال"]}, lang="ar")[0],
	"بطاقة الهوية - أحمد مثال.pdf",
)
