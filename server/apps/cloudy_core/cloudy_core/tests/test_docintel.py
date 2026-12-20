# ruff: noqa: RUF001
"""Document Intelligence (D-192): synthetic documents in French, English, German and Arabic. No real data."""

import datetime as dt
import unittest

from cloudy_core.docintel.analyze import analyze

TODAY = dt.date(2027, 1, 10)
PEOPLE = [{"id": "acct-marie", "name": "Marie Testeur"}, {"id": "acct-paul", "name": "Paul Autre"}]


def run(text: str, source: str = "home", lang: str = "en", people=None) -> dict:
	return analyze(
		lines=text.strip("\n").split("\n"), source=source, today=TODAY, people=people or [], lang=lang
	)


def v(f):
	return f["value"] if f else None


class TestAppointments(unittest.TestCase):
	def test_french_medical_card(self):
		r = run(
			"""
Cabinet médical des Tilleuls
Dr Anne Exemple
Rendez-vous
Patient : Marie Testeur, née le 02.03.1985
Mardi 19 janvier 2027 à 14h30
Avenue des Tests 12
1200 Genève
Merci d'apporter votre carte d'assurance.
""",
			people=PEOPLE,
		)
		a = r["appointment"]
		self.assertEqual(r["language"], "fr")
		self.assertEqual(v(a["date"]), "2027-01-19")
		self.assertEqual(a["date"]["confidence"], "high")
		self.assertEqual(v(a["start"]), "14:30")
		self.assertIsNone(a["end"])  # no end written: none invented
		self.assertEqual(v(a["professional"]), "Dr Anne Exemple")
		self.assertEqual(v(a["location"]), "Avenue des Tests 12, 1200 Genève")
		self.assertEqual(v(a["person_name"]), "Marie Testeur")
		self.assertEqual(v(a["person_account"]), {"id": "acct-marie", "name": "Marie Testeur"})
		self.assertIn("Merci d'apporter votre carte d'assurance.", v(a["instructions"]))
		self.assertEqual(r["classification"]["destination"], "agenda")

	def test_english_letter_keeps_the_letter_date_apart(self):
		r = run("""
Riverside Dental Practice
14 Mill Road, Testford
3 January 2027
Dear Mr Sample,
Your appointment is scheduled for Monday, February 8, 2027 at 9:15 am.
Please arrive 10 minutes early and bring your appointment card.
""")
		a = r["appointment"]
		self.assertEqual(v(a["date"]), "2027-02-08")
		self.assertEqual(v(a["start"]), "09:15")
		self.assertEqual(len(a["items"]), 1)
		self.assertEqual(v(a["person_name"]), "Sample")
		self.assertEqual(a["person_name"]["confidence"], "medium")
		self.assertIsNone(a["person_account"])  # no account list: never matched
		self.assertEqual(v(a["title"]), "Dentist appointment")  # its kind (D-195), not the practice

	def test_german_range_and_labelled_place(self):
		r = run("""
Praxis Dr. med. Hans Muster
Terminbestätigung
Sehr geehrte Frau Beispiel,
Ihr Termin: Donnerstag, 14.01.2027, 10:30 – 11:00 Uhr
Ort: Bahnhofstrasse 5, 8001 Zürich
Bitte nüchtern erscheinen.
""")
		a = r["appointment"]
		self.assertEqual(r["language"], "de")
		self.assertEqual(v(a["date"]), "2027-01-14")
		self.assertEqual((v(a["start"]), v(a["end"])), ("10:30", "11:00"))
		self.assertEqual(v(a["location"]), "Bahnhofstrasse 5, 8001 Zürich")
		self.assertEqual(a["location"]["confidence"], "high")
		self.assertEqual(v(a["professional"]), "Dr. med. Hans Muster")
		self.assertEqual(v(a["instructions"]), ["Bitte nüchtern erscheinen."])

	def test_arabic_card_with_arabic_digits(self):
		r = run("""
مستشفى المدينة
موعد
المريض: سارة مثال
يوم الثلاثاء ٢٦ يناير ٢٠٢٧ الساعة ١٠:٣٠ صباحا
العنوان: شارع الاختبار ٧
يرجى إحضار بطاقة التأمين
""")
		a = r["appointment"]
		self.assertEqual(r["language"], "ar")
		self.assertEqual(v(a["date"]), "2027-01-26")
		self.assertEqual(v(a["start"]), "10:30")
		self.assertEqual(v(a["person_name"]), "سارة مثال")
		self.assertEqual(v(a["location"]), "شارع الاختبار 7")
		self.assertEqual(r["classification"]["destination"], "agenda")

	def test_arabic_evening_time(self):
		r = run("موعد\nيوم الخميس ٢١ يناير ٢٠٢٧ الساعة ٦:١٥ مساء")
		self.assertEqual(v(r["appointment"]["start"]), "18:15")

	def test_ambiguous_numeric_order_is_reported(self):
		r = run("Appointment confirmation\nYour appointment: 03/04/2027 at 10:00")
		d = r["appointment"]["date"]
		self.assertEqual(d["confidence"], "low")
		self.assertEqual(d["note"], "ambiguous_order")
		self.assertEqual({d["value"], *d["alternatives"]}, {"2027-04-03", "2027-03-04"})

	def test_weekday_settles_the_order(self):
		r = run(
			"Appointment confirmation\nYour appointment: Thursday 03/04/2027 at 10:00"
		)  # 4 March 2027 is a Thursday
		d = r["appointment"]["date"]
		self.assertEqual((d["value"], d["note"]), ("2027-03-04", "order_from_weekday"))

	def test_missing_year(self):
		r = run("Rendez-vous le mardi 19 janvier à 9h")
		self.assertEqual(v(r["appointment"]["date"]), "2027-01-19")
		self.assertEqual(r["appointment"]["date"]["note"], "year_from_weekday")
		r = run("Rendez-vous le 20 janvier à 9h")
		self.assertEqual(r["appointment"]["date"]["confidence"], "low")
		self.assertEqual(r["appointment"]["date"]["note"], "year_assumed")

	def test_birth_date_and_deadline_are_not_the_appointment(self):
		r = run(
			"Patient : Paul Autre, né le 02.03.1985\nRendez-vous : 21.01.2027 à 15h00\nFacture payable jusqu'au 31.01.2027"
		)
		self.assertEqual(v(r["appointment"]["date"]), "2027-01-21")
		self.assertEqual(len(r["appointment"]["items"]), 1)

	def test_incomplete_letter_leaves_fields_empty(self):
		r = run("Convocation\nVeuillez vous présenter au secrétariat de l'école.")
		a = r["appointment"]
		self.assertIsNone(a["date"])
		self.assertIsNone(a["start"])
		self.assertIsNone(a["location"])
		self.assertEqual(r["classification"]["kind"], "appointment")

	def test_time_without_date_is_not_completed(self):
		r = run("Rendez-vous\nà 16h00 au secrétariat")
		self.assertIsNone(r["appointment"]["date"])
		self.assertEqual(r["appointment"]["start"]["note"], "no_date")

	def test_several_appointments_are_offered_not_merged(self):
		r = run("""
Séances de physiothérapie
Lundi 11 janvier 2027 à 08h00
Lundi 18 janvier 2027 à 08h00
Lundi 25 janvier 2027 à 08h00
""")
		a = r["appointment"]
		self.assertEqual([v(i["date"]) for i in a["items"]], ["2027-01-11", "2027-01-18", "2027-01-25"])
		self.assertIsNone(v(a["date"]))
		self.assertEqual(a["date"]["note"], "several_dates")

	def test_only_listed_accounts_are_matched(self):
		r = run("Rendez-vous\nPatiente : Claire Inconnue\nLundi 11 janvier 2027 à 08h00", people=PEOPLE)
		self.assertEqual(v(r["appointment"]["person_name"]), "Claire Inconnue")
		self.assertIsNone(r["appointment"]["person_account"])

	def test_street_number_is_not_a_time(self):
		r = run("Rendez-vous le 21.01.2027\nLieu : 12 Hauptstrasse, 8000 Zürich")
		self.assertIsNone(r["appointment"]["start"])


class TestObligations(unittest.TestCase):
	def test_french_invoice(self):
		r = run(
			"""
Électricité Test SA
Facture n° 2027-0042
Date de facture : 05.01.2027
Période : 01.12.2026 - 31.12.2026
Sous-total CHF 100.00
TVA 8.1 % CHF 8.10
Total à payer CHF 108.10
Payable jusqu'au 04.02.2027
Électricité Test SA, Rue de l'Exemple 1, 1000 Lausanne
""",
			lang="fr",
		)
		o = r["obligation"]
		self.assertEqual(v(o["document_type"]), "invoice")
		self.assertEqual(v(o["invoice_date"]), "2027-01-05")
		self.assertEqual(v(o["due_date"]), "2027-02-04")
		self.assertEqual(v(o["suggested_due"]), "2027-02-04")
		self.assertEqual((v(o["amount"]), v(o["currency"])), (108.10, "CHF"))
		self.assertEqual(o["amount"]["confidence"], "high")
		self.assertIsNone(o["recurrence"])  # a monthly period is not a recurrence
		self.assertEqual(v(o["issuer"]), "Électricité Test SA")
		self.assertEqual(v(o["title"]), "Électricité Test SA – Facture")
		self.assertEqual(r["classification"]["destination"], "tempo")
		self.assertEqual(r["document_type"], "invoice")

	def test_due_date_from_written_terms_only(self):
		r = run("Facture\nDate de facture : 05.01.2027\nMontant à payer CHF 50.00\nPayable dans les 30 jours")
		o = r["obligation"]
		self.assertEqual((v(o["due_date"]), o["due_date"]["note"]), ("2027-02-04", "computed_from_terms"))
		r = run("Facture\nDate de facture : 05.01.2027\nMontant à payer CHF 50.00")
		self.assertIsNone(r["obligation"]["due_date"])
		self.assertIsNone(r["obligation"]["suggested_due"])

	def test_english_domain_renewal(self):
		r = run("""
ExampleHost Ltd
Domain name renewal notice
Your domain sample-family.ch expires on 15 March 2027.
It renews automatically every year unless cancelled.
Renewal price: CHF 18.00 per year
Please pay by 1 March 2027.
""")
		o = r["obligation"]
		self.assertEqual(v(o["document_type"]), "domain_renewal")
		self.assertEqual(v(o["domain"]), "sample-family.ch")
		self.assertEqual(v(o["renewal_date"]), "2027-03-15")
		self.assertEqual(v(o["due_date"]), "2027-03-01")
		self.assertEqual(v(o["recurrence"]), {"freq": "yearly", "interval": 1})
		self.assertEqual(o["recurrence"]["confidence"], "medium")  # always confirmed by the person
		self.assertEqual(v(o["amount"]), 18.0)
		self.assertEqual(v(o["title"]), "Domain renewal – sample-family.ch")

	def test_german_premium_with_explicit_renewal(self):
		r = run("""
Beispiel Versicherung AG
Prämienrechnung 2027
Police Nr. 12-345.678
Jahresprämie CHF 1'234.50
Zahlbar bis 31.01.2027
Der Vertrag verlängert sich automatisch um ein Jahr.
""")
		o = r["obligation"]
		self.assertEqual(v(o["document_type"]), "insurance")
		self.assertEqual((v(o["amount"]), v(o["currency"])), (1234.5, "CHF"))
		self.assertEqual(v(o["due_date"]), "2027-01-31")
		self.assertEqual(v(o["recurrence"]), {"freq": "yearly", "interval": 1})

	def test_reminder_takes_the_amount_to_pay_with_fees(self):
		r = run("""
Muster Telecom AG
Zahlungserinnerung
Rechnung vom 02.12.2026 über CHF 59.90
Mahngebühr CHF 10.00
Zu bezahlen: CHF 69.90
Zahlbar bis 20.01.2027
""")
		o = r["obligation"]
		self.assertEqual(v(o["document_type"]), "payment_reminder")
		self.assertEqual(v(o["amount"]), 69.90)
		self.assertEqual(v(o["invoice_date"]), "2026-12-02")
		self.assertEqual(v(o["due_date"]), "2027-01-20")

	def test_arabic_invoice(self):
		r = run(
			"""
فاتورة
تاريخ الفاتورة: 03/01/2027
المبلغ المستحق: 250.00 درهم
تاريخ الاستحقاق: 31/01/2027
""",
			lang="ar",
		)
		o = r["obligation"]
		self.assertEqual(v(o["invoice_date"]), "2027-01-03")
		self.assertEqual(v(o["due_date"]), "2027-01-31")
		self.assertEqual((v(o["amount"]), v(o["currency"])), (250.0, "AED"))
		self.assertEqual(v(o["title"]), "فاتورة")

	def test_ambiguous_amounts_are_not_chosen(self):
		r = run("Avis\nMontant CHF 40.00\nMontant CHF 55.00")
		a = r["obligation"]["amount"]
		self.assertIsNone(a["value"])
		self.assertEqual(sorted(a["alternatives"]), [40.0, 55.0])

	def test_explicit_monthly_subscription(self):
		r = run("Abonnement Fitness Test\nCotisation CHF 49.00, prélevée automatiquement chaque mois")
		self.assertEqual(v(r["obligation"]["recurrence"]), {"freq": "monthly", "interval": 1})

	def test_monthly_invoice_is_not_recurring(self):
		r = run("Facture mensuelle de décembre 2026\nTotal à payer CHF 79.00\nÉchéance : 31.01.2027")
		self.assertIsNone(r["obligation"]["recurrence"])

	def test_receipt_is_never_marked_paid(self):
		r = run("Quittung\nBezahlt am 05.01.2027\nBetrag CHF 20.00")
		o = r["obligation"]
		self.assertEqual(v(o["document_type"]), "receipt")
		self.assertEqual(o["paid_note"]["note"], "already_paid")
		self.assertNotIn("status", o)

	def test_account_numbers_never_become_instructions(self):
		r = run(
			"Facture\nVeuillez payer sur IBAN CH93 0076 2011 6238 5295 7\nVeuillez conserver ce document."
		)
		self.assertEqual(v(r["obligation"]["instructions"]), ["Veuillez conserver ce document."])


class TestClassification(unittest.TestCase):
	def test_context_is_strong_evidence(self):
		text = "Facture\nTotal à payer CHF 108.10\nPayable jusqu'au 04.02.2027"
		r = run(text, source="agenda")
		self.assertEqual(r["classification"]["destination"], "agenda")
		self.assertEqual(r["classification"]["suggestion"], "tempo")
		r = run(text, source="tempo")
		self.assertEqual(
			(r["classification"]["destination"], r["classification"]["confidence"]), ("tempo", "high")
		)

	def test_general_letter_goes_to_drive(self):
		r = run("Association des Tests\nAssemblée générale\nNous vous remercions de votre soutien.")
		self.assertEqual(r["classification"]["destination"], "drive")

	def test_empty_scan(self):
		r = run("  \n ")
		self.assertTrue(r["empty"])
		self.assertEqual(r["classification"]["kind"], "empty")
		self.assertIsNone(r["appointment"]["date"])

	def test_layout_input_matches_plain_lines(self):
		lines = ["Rendez-vous", "Mardi 19 janvier 2027 à 14h30"]
		layout = {
			"pages": [
				{
					"w": 595,
					"h": 842,
					"lines": [{"t": t, "x": 50, "y": 100 + 20 * i, "s": 11} for i, t in enumerate(lines)],
				}
			]
		}
		a = analyze(layout=layout, source="agenda", today=TODAY)
		self.assertEqual(v(a["appointment"]["date"]), "2027-01-19")


def page(w, h, boxes):
	"""A page in the shared layout: boxes (text, x, y[, reader confidence]) in the page's own units."""
	return {
		"w": w,
		"h": h,
		"lines": [
			{"t": b[0], "x": b[1], "y": b[2], "s": 10, **({"c": b[3]} if len(b) > 3 else {})} for b in boxes
		],
	}


def scan(*pages, source="home", lang="en", people=None):
	return analyze(layout={"pages": list(pages)}, source=source, today=TODAY, people=people or [], lang=lang)


class TestFormats(unittest.TestCase):
	"""Recognition depends on the content only: card, receipt, A5 landscape, multi-page, both sides, handwriting."""

	CARD = (
		("Dr Léa Exemple", 10, 12),
		("Cabinet de pédiatrie", 10, 28),
		("Prochain rendez-vous", 10, 60),
		("Date :", 10, 85),
		("Ven. 22.01.2027", 80, 86),
		("Heure :", 10, 105),
		("16h15", 80, 104),
	)

	def test_business_card_with_label_and_value_side_by_side(self):
		r = scan(page(255, 155, self.CARD))
		a = r["appointment"]
		self.assertEqual((v(a["date"]), v(a["start"])), ("2027-01-22", "16:15"))
		self.assertEqual(a["date"]["confidence"], "high")
		self.assertEqual(r["classification"]["destination"], "agenda")

	def test_same_card_at_another_scale_and_unknown_size(self):
		big = [(t, x * 4, y * 4) for t, x, y in self.CARD]
		r = analyze(
			layout={"pages": [{"lines": [{"t": t, "x": x, "y": y, "s": 40} for t, x, y in big]}]}, today=TODAY
		)
		self.assertEqual((v(r["appointment"]["date"]), v(r["appointment"]["start"])), ("2027-01-22", "16:15"))

	def test_handwritten_card_leaves_uncertain_fields_for_confirmation(self):
		boxes = [b if b[0] != "Ven. 22.01.2027" else (*b, 0.3) for b in self.CARD]
		boxes = [b if b[0] != "16h15" else (*b, 0.9) for b in boxes]
		r = scan(page(255, 155, boxes))
		a = r["appointment"]
		self.assertEqual(v(a["date"]), "2027-01-22")
		self.assertEqual((a["date"]["confidence"], a["date"]["note"]), ("low", "uncertain_reading"))
		self.assertEqual(a["start"]["confidence"], "high")
		self.assertEqual(r["uncertain_lines"], 1)

	def test_long_narrow_receipt(self):
		items = [("Pain complet", 4, 60), ("3.20", 130, 60), ("Croissant", 4, 75), ("1.80", 130, 75)]
		items += [(f"Article {i}", 4, 90 + 15 * i) for i in range(40)]
		r = scan(
			page(
				165,
				1400,
				[
					("Boulangerie Test Sàrl", 4, 10),
					("Ticket de caisse", 4, 30),
					*items,
					("TOTAL CHF", 4, 800),
					("12.40", 130, 800),
					("Payé par carte", 4, 820),
					("12.01.2027 08:14", 4, 840),
				],
			)
		)
		o = r["obligation"]
		self.assertEqual((v(o["amount"]), v(o["currency"])), (12.40, "CHF"))
		self.assertEqual(v(o["document_type"]), "receipt")
		self.assertEqual(r["classification"]["destination"], "drive")

	def test_landscape_a5_letter(self):
		r = scan(
			page(
				595,
				420,
				[
					("Gemeinde Testdorf – Einwohnerkontrolle", 40, 30),
					("Einladung zum Termin", 40, 80),
					("Ihr Termin: Mittwoch, 27.01.2027, 09:00 Uhr", 40, 120),
					("Ort: Gemeindehaus, Schalter 2", 40, 140),
				],
			)
		)
		a = r["appointment"]
		self.assertEqual((v(a["date"]), v(a["start"])), ("2027-01-27", "09:00"))
		self.assertEqual(v(a["location"]), "Gemeindehaus, Schalter 2")

	def test_multi_page_invoice_total_on_the_last_page(self):
		first = page(
			595,
			842,
			[
				("Exemple Services SA", 40, 40),
				("Facture", 40, 90),
				("Date de facture : 08.01.2027", 40, 110),
				*[(f"Prestation {i}", 40, 150 + 20 * i) for i in range(25)],
			],
		)
		last = page(
			595,
			842,
			[
				("Sous-total", 40, 60),
				("CHF 1'157.00", 400, 60),
				("TVA 8.1 %", 40, 80),
				("CHF 93.00", 400, 80),
				("Total à payer", 40, 100),
				("CHF 1'250.00", 400, 100),
				("Payable jusqu'au 15.02.2027", 40, 130),
				("Exemple Services SA", 40, 800),
			],
		)
		r = scan(first, last, lang="fr")
		o = r["obligation"]
		self.assertEqual(r["pages"], 2)
		self.assertEqual(
			(v(o["amount"]), v(o["due_date"]), v(o["invoice_date"])), (1250.0, "2027-02-15", "2027-01-08")
		)

	def test_both_sides_of_a_card(self):
		front = page(
			255,
			155,
			[("Centre médical Test", 10, 10), ("Rendez-vous", 10, 40), ("Patient : Paul Autre", 10, 70)],
		)
		back = page(255, 155, [("Jeudi 28 janvier 2027", 10, 20), ("11h00", 10, 40)])
		r = scan(front, back, people=PEOPLE)
		a = r["appointment"]
		self.assertEqual((v(a["date"]), v(a["start"])), ("2027-01-28", "11:00"))
		self.assertEqual(v(a["person_account"]), {"id": "acct-paul", "name": "Paul Autre"})

	def test_arabic_card_boxes_read_right_to_left(self):
		r = scan(
			page(
				255,
				155,
				[
					("موعد", 200, 10),
					("الموعد:", 200, 50),
					("٢٦/٠١/٢٠٢٧", 40, 50),
					("الساعة", 200, 80),
					("١٠:٣٠", 60, 80),
				],
			)
		)
		a = r["appointment"]
		self.assertEqual((v(a["date"]), v(a["start"])), ("2027-01-26", "10:30"))

	def test_two_columns_of_prose_stay_apart(self):
		r = scan(
			page(
				595,
				842,
				[
					("Nous vous rappelons votre rendez-vous", 40, 100),
					("Merci de vous munir de vos documents", 320, 100),
					("Rendez-vous : lundi 18 janvier 2027 à 10h00", 40, 140),
				],
			)
		)
		self.assertEqual(r["appointment"]["instructions"]["value"], ["Merci de vous munir de vos documents"])


if __name__ == "__main__":
	unittest.main()


DENTAL_CARD = """
CABINET DENTAIRE DU LAC
Dr méd. dent. Paul Exemple
Rue des Tilleuls 12
1260 Nyon
Tél. 022 361 45 78
Mia Testeur
Vos prochains rendez-vous:
Dr Claire Modèle:
Mer 18 nov 2026 13 h 30
Mer 2 déc 2026 13 h 00
En cas d'empêchement, merci d'annuler 24 heures à l'avance.
"""
CARD_DAY = dt.date(2026, 11, 1)
OWNER = {"id": "acct-owner", "name": "Sam Owner"}
MIA = {"id": "acct-mia", "name": "Mia Testeur"}


def card(
	text=DENTAL_CARD, people=(OWNER,), hints=(), me="acct-owner", source="agenda", today=CARD_DAY, lang="fr"
):
	return analyze(
		lines=text.strip("\n").split("\n"),
		source=source,
		today=today,
		people=list(people),
		lang=lang,
		hints=list(hints),
		me=me,
	)


class TestAcceptanceCards(unittest.TestCase):
	"""D-195: the classes of problems found with a real appointment card on 2026-12-20 (synthetic equivalents)."""

	def test_dental_card_reads_every_field(self):
		a = card(people=[OWNER, MIA])["appointment"]
		self.assertEqual(v(a["title"]), "Rendez-vous chez le dentiste - Mia")
		self.assertEqual(v(a["professional"]), "Dr Claire Modèle")  # the one above the dates
		self.assertIn("Dr méd. dent. Paul Exemple", a["professional"]["alternatives"])  # the letterhead
		self.assertEqual(v(a["location"]), "Cabinet Dentaire du Lac, Rue des Tilleuls 12, 1260 Nyon")
		self.assertEqual(v(a["person_name"]), "Mia Testeur")
		self.assertEqual(
			[(v(i["date"]), v(i["start"])) for i in a["items"]],
			[("2026-11-18", "13:30"), ("2026-12-02", "13:00")],
		)
		self.assertTrue(all(i["end"] is None for i in a["items"]))  # no end written: none invented
		self.assertIn("En cas d'empêchement, merci d'annuler 24 heures à l'avance.", v(a["instructions"]))
		self.assertEqual(a["auto"], {"ready": [0, 1], "review": [], "assignee": MIA})

	def test_cases_of_the_person_concerned(self):
		# B: nobody with an account: the name goes in the title, the appointment stays the scanner's.
		a = card()["appointment"]
		self.assertEqual(v(a["title"]), "Rendez-vous chez le dentiste - Mia Testeur")
		self.assertIsNone(a["person_account"])
		self.assertIsNone(a["auto"]["assignee"])
		self.assertEqual(a["auto"]["ready"], [0, 1])
		# C: an inactive account or one without Agenda is not in `people`: same as B.
		# Known names (hints) are only for the title: the given name, never an assignee.
		a = card(hints=["Mia Testeur"])["appointment"]
		self.assertEqual(v(a["title"]), "Rendez-vous chez le dentiste - Mia")
		self.assertIsNone(a["auto"]["assignee"])
		# The scanning person's own card: no name in the title, nobody else concerned.
		a = card(people=[OWNER, MIA], me="acct-mia")["appointment"]
		self.assertEqual(v(a["title"]), "Rendez-vous chez le dentiste")
		self.assertIsNone(a["auto"]["assignee"])
		# D: nobody named at all.
		a = card(DENTAL_CARD.replace("Mia Testeur\n", ""))["appointment"]
		self.assertEqual(v(a["title"]), "Rendez-vous chez le dentiste")
		self.assertIsNone(a["person_name"])

	def test_ambiguous_people_are_never_assigned(self):
		text = DENTAL_CARD.replace("Mia Testeur\n", "Patients : Mia Testeur, Léo Testeur\n")
		leo = {"id": "acct-leo", "name": "Léo Testeur"}
		a = card(text, people=[OWNER, MIA, leo])["appointment"]
		self.assertIsNone(v(a["person_account"]))
		self.assertEqual(a["person_account"]["note"], "several_accounts")
		self.assertEqual(a["auto"]["ready"], [])  # reviewed: the person chooses who it concerns
		self.assertIsNone(a["auto"]["assignee"])

	def test_account_names_with_particles_and_doctors_named_like_an_account(self):
		lina = {"id": "acct-lina", "name": "Lina Al Exemple"}
		a = card(DENTAL_CARD.replace("Mia Testeur", "EXEMPLE Lina"), people=[OWNER, lina])["appointment"]
		self.assertEqual(v(a["person_account"]), lina)
		self.assertEqual(v(a["title"]), "Rendez-vous chez le dentiste - Lina")
		# The treating doctor's line never names the patient.
		claire = {"id": "acct-claire", "name": "Claire Modèle"}
		a = card(DENTAL_CARD.replace("Mia Testeur\n", ""), people=[OWNER, claire])["appointment"]
		self.assertIsNone(a["person_account"])

	def test_swiss_and_french_time_notations(self):
		for written, want in (
			("13h30", "13:30"),
			("13 h 30", "13:30"),
			("13h 30", "13:30"),
			("13 h30", "13:30"),
			("13:30", "13:30"),
			("13.30", "13:30"),  # a dot beside the date on the same line
			("14h05", "14:05"),
			("à 9.15", "09:15"),
		):
			with self.subTest(written=written):
				a = card(f"Rendez-vous\nMer 18 nov 2026 {written}\n")["appointment"]
				self.assertEqual(v(a["items"][0]["start"]), want)

	def test_numbers_that_are_not_times(self):
		a = card(
			"""
Rendez-vous
Mer 18 nov 2026 14h00
Tél. 022 361 45 78
Réf. 13.30
1260 Nyon
CHF 13.30
"""
		)["appointment"]
		self.assertEqual([(v(i["date"]), v(i["start"])) for i in a["items"]], [("2026-11-18", "14:00")])
		self.assertIsNone(a["end"])
		# A dot alone, with no date or time word, is not a time; a date's own dots never are.
		a = card("Rendez-vous\nMontant 13.30\nLe 18.11.2026\n")["appointment"]
		self.assertIsNone(a["items"][0]["start"] if a["items"] else None)
		a = card("Rendez-vous\nMer 18 nov 2026, CHF 13.30\n")["appointment"]
		self.assertIsNone(a["items"][0]["start"])

	def test_several_doctors_and_places_on_one_card(self):
		a = card(
			"""
Centre médical Exemple
Vos prochains rendez-vous:
Dr Anne Exemple
Lieu : Site de Morges
Lun 23 nov 2026 08h15
Dr Marc Essai
Lieu : Site de Nyon
Jeu 26 nov 2026 16 h 45
"""
		)["appointment"]
		self.assertEqual([v(i["professional"]) for i in a["items"]], ["Dr Anne Exemple", "Dr Marc Essai"])
		self.assertEqual([v(i["location"]) for i in a["items"]], ["Site de Morges", "Site de Nyon"])
		self.assertEqual(a["auto"]["ready"], [0, 1])

	def test_explicit_end_time_is_kept(self):
		a = card("Rendez-vous\nMer 18 nov 2026 de 13h30 à 14h15\n")["appointment"]
		self.assertEqual((v(a["start"]), v(a["end"])), ("13:30", "14:15"))

	def test_past_and_unclear_appointments_go_to_review(self):
		a = card(today=dt.date(2026, 11, 25))["appointment"]  # the first date has passed
		self.assertEqual(a["items"][0]["date"]["note"], "in_past")
		self.assertEqual(v(a["items"][0]["date"]), "2026-11-18")  # never moved to a future date
		self.assertEqual(a["auto"], {"ready": [1], "review": [0], "assignee": None})
		# A date without a time, a date without a year, an ambiguous order: reviewed.
		for text in ("Rendez-vous\nMer 18 nov 2026\n", "Rendez-vous\n18 novembre à 13h30\n"):
			with self.subTest(text=text):
				self.assertEqual(card(text)["appointment"]["auto"]["ready"], [])
		a = card("Appointment\n04/05/2027 at 10:00\n", lang="en")["appointment"]
		self.assertEqual(a["auto"]["ready"], [])

	def test_placeholders_are_not_dates(self):
		a = card("Rendez-vous\nDate : __.__.____ à __h__\nJJ.MM.AAAA\n")["appointment"]
		self.assertEqual(a["items"], [])
		self.assertIsNone(a["auto"])

	def test_home_creates_only_clear_appointments(self):
		self.assertEqual(card(source="home")["appointment"]["auto"]["ready"], [0, 1])
		bill = card(
			"Facture\nMontant total CHF 120.00\nPayable jusqu'au 30.11.2026\nRendez-vous le 18 nov 2026 à 9h00\n",
			source="home",
		)["appointment"]
		self.assertEqual(bill["auto"]["ready"], [])  # mixed: the person chooses the destination


# The structure of the card met in the iPhone acceptance of 2026-12-20, with synthetic names and address: a practice
# named without "cabinet", a practitioner with a particle and a compound surname, titles after the name, a dotted
# street abbreviation, the postcode line carrying the phone, a website, an access code, two appointments.
ACCEPTANCE_CARD = """
CENTRE DENTAIRE DE LA CÔTE
Dresse Anne-Laure de Montmollin-Exemple
Médecin-dentiste SSO
Av. du Mont-Blanc 14
CH-1196 Gland · Tél. 022 364 12 34
www.dentaire-exemple.ch
Mia Testeur
Vos prochains rendez-vous
Mercredi 18 novembre 2026 à 13h30
Mercredi 2 décembre 2026 à 13h00
Code d'accès parking : 4521
En cas d'empêchement, merci de nous avertir 24 heures à l'avance.
"""
# An A4 letter: the street on its own line, a floor between it and the town, a German-speaking practitioner.
A4_LETTER = """
Praxis für Zahnmedizin
Dr. med. dent. Marc von Allmen
Ch. des Tines 3
2e étage
1260 Nyon
Nyon, le 2 novembre 2026
Madame Mia Testeur
Rue Exemple 1
1000 Lausanne
Votre rendez-vous
Nous vous confirmons votre rendez-vous le jeudi 19 novembre 2026 à 9 h 15.
"""


class TestAcceptanceRealDocument(unittest.TestCase):
	def test_two_appointments_are_two_items_with_their_own_times(self):
		a = card(ACCEPTANCE_CARD, people=[OWNER, MIA])["appointment"]
		self.assertEqual(
			[(v(i["date"]), v(i["start"])) for i in a["items"]],
			[("2026-11-18", "13:30"), ("2026-12-02", "13:00")],
		)
		self.assertEqual(a["auto"]["ready"], [0, 1])  # both clear before their day
		self.assertEqual(a["auto"]["assignee"], MIA)
		self.assertNotIn("45:21", [v(i["start"]) for i in a["items"]])  # the access code is not a time

	def test_past_appointments_keep_their_printed_dates_and_are_reviewed(self):
		a = card(ACCEPTANCE_CARD, people=[OWNER, MIA], today=dt.date(2026, 12, 20))["appointment"]
		self.assertEqual(
			[(v(i["date"]), v(i["start"])) for i in a["items"]],
			[("2026-11-18", "13:30"), ("2026-12-02", "13:00")],
		)
		self.assertEqual([i["date"]["note"] for i in a["items"]], ["in_past", "in_past"])
		self.assertEqual((a["auto"]["ready"], a["auto"]["review"]), ([], [0, 1]))

	def test_address_practice_and_practitioner(self):
		a = card(ACCEPTANCE_CARD, people=[OWNER, MIA])["appointment"]
		self.assertEqual(v(a["location"]), "Centre Dentaire de la Côte, Av. du Mont-Blanc 14, CH-1196 Gland")
		self.assertEqual(v(a["professional"]), "Dresse Anne-Laure de Montmollin-Exemple")
		self.assertEqual(v(a["organisation"]), "CENTRE DENTAIRE DE LA CÔTE")
		self.assertIn("merci de nous avertir", " ".join(v(a["instructions"])))

	def test_a4_letter_address_across_lines(self):
		a = card(A4_LETTER, people=[OWNER, MIA], today=dt.date(2026, 11, 3))["appointment"]
		self.assertEqual([(v(i["date"]), v(i["start"])) for i in a["items"]], [("2026-11-19", "09:15")])
		self.assertEqual(v(a["professional"]), "Dr. med. dent. Marc von Allmen")
		self.assertIn("Ch. des Tines 3, 1260 Nyon", v(a["location"]))

	def test_swiss_street_forms(self):
		for street, town, want in (
			("Av. de la Gare 1", "1003 Lausanne", "Av. de la Gare 1, 1003 Lausanne"),
			("Ch. des Tines 3", "1260 Nyon", "Ch. des Tines 3, 1260 Nyon"),
			("Bahnhofstrasse 21", "3011 Bern", "Bahnhofstrasse 21, 3011 Bern"),
			("Seestr. 10", "8002 Zürich", "Seestr. 10, 8002 Zürich"),
			("Grand-Rue 12", "1260 Nyon  Tél. 022 361 45 78", "Grand-Rue 12, 1260 Nyon"),
			("12, rue de l'Église", "1196 Gland | info@exemple.ch", "12, rue de l'Église, 1196 Gland"),
			("Route de Genève 8 - 1260 Nyon - Tél. 022 361 00 00", None, "Route de Genève 8, 1260 Nyon"),
		):
			with self.subTest(street=street):
				text = (
					f"Rendez-vous\n{street}\n{town}\nMer 18 nov 2026 14h00\n"
					if town
					else f"Rendez-vous\n{street}\nMer 18 nov 2026 14h00\n"
				)
				self.assertEqual(v(card(text)["appointment"]["location"]), want)

	def test_titles_follow_the_interface_language(self):
		for lang, want in (
			("fr", "Rendez-vous chez le dentiste - Mia"),
			("en", "Dentist appointment - Mia"),
			("ar", "موعد طبيب الأسنان - Mia"),
		):
			with self.subTest(lang=lang):
				a = card(ACCEPTANCE_CARD, people=[OWNER, MIA], lang=lang)["appointment"]
				self.assertEqual(v(a["title"]), want)

	def test_unmatched_inactive_or_unknown_people_still_give_a_title(self):
		# Mia has no account here (not in the people who can use Agenda): her name stays in the title only.
		a = card(ACCEPTANCE_CARD, people=[OWNER])["appointment"]
		self.assertIsNone(a["person_account"])
		self.assertIsNone(a["auto"]["assignee"])
		self.assertEqual(v(a["title"]), "Rendez-vous chez le dentiste - Mia Testeur")
		self.assertEqual(a["auto"]["ready"], [0, 1])


class TestAppointmentNames(unittest.TestCase):
	"""D-195: an appointment card scanned with automatic naming was saved as "Scan 2026-12-20.pdf": the shared
	naming engine had no appointment type. Synthetic card."""

	def name(self, people=(), lang="fr", text=DENTAL_CARD):
		from cloudy_core.docintel import naming

		return naming.name_for(
			text.strip("\n"), dt.datetime(2026, 11, 1, 9, 30), {"known_people": list(people)}, None, lang
		)

	def test_kind_and_person(self):
		name, info = self.name(["Mia Testeur"])
		self.assertEqual(name, "Rendez-vous chez le dentiste - Mia.pdf")
		self.assertEqual((info["type"], info["result"]), ("appointment", "named"))
		self.assertEqual(self.name(["Mia Testeur"], "en")[0], "Dentist appointment - Mia.pdf")
		self.assertEqual(self.name(["Mia Testeur"], "ar")[0], "موعد طبيب الأسنان - Mia.pdf")

	def test_without_a_known_person_the_time_stays(self):
		name, info = self.name()
		self.assertEqual(info["result"], "type-only")
		self.assertEqual(name, "Rendez-vous chez le dentiste - Scan 2026-11-01 09-30-00.pdf")

	def test_no_numbers_or_private_details(self):
		name, _ = self.name(
			["Mia Testeur"], text=DENTAL_CARD.replace("Mia Testeur", "Mia Testeur  AVS 756.1234.5678.97")
		)
		self.assertNotRegex(name, r"\d{3}\.\d{4}")
		self.assertNotIn("022", name)

	def test_other_types_are_unchanged(self):
		from cloudy_core.docintel import naming

		name, info = naming.name_for(
			"Swisscom (Suisse) SA\nFacture\nDate de facture : 05.12.2026\nMontant total CHF 79.90\nPayable jusqu'au 31.12.2026",
			dt.datetime(2026, 12, 6, 10, 0),
			{},
			None,
			"fr",
		)
		self.assertEqual(info["type"], "invoice")
		self.assertTrue(name.startswith("Facture - Swisscom"), name)
