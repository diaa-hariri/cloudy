# ruff: noqa: RUF001, RUF002, E741, B905, RUF005
# (Arabic letters are content, not look-alikes; the rules are kept as validated in the Cloudy Scan Bridge.)
"""Scanned document recognition and naming (D-174, D-178, D-182), from the Cloudy Scan Bridge: deterministic,
local, no model. Shared by the iPhone scanner (Drive "+" › Scan) and the integrated printer scanner.

name_for(text, scanned_at, config) -> (filename | None, info). The filename is None when recognition is uncertain:
the caller keeps the timestamp name. `info` holds only the type, the score and WHICH fields were found, never their
values, so it can be logged and journaled. Rules:
  * a document type is chosen only with score >= MIN_SCORE and a margin >= MIN_MARGIN over the next type;
  * a field is used only when it was read unambiguously (labelled date, MRZ with valid check digits, a person from the
    configured list, a known issuer or a legal-form name repeated in the document); nothing is guessed or completed;
  * identity, passport, account, IBAN, AVS and other numbers never go into a name (final filter drops a component
    that looks like one);
  * types and labels are data (DOC_TYPES); config.json can add types, issuers and people (see docs/implementation/SCAN-NAMING.md).
"""

from __future__ import annotations

import datetime as dt
import re
import unicodedata

from cloudy_core.docintel import titles

MIN_SCORE, MIN_MARGIN = 5, 3
TOP_LINES = 14  # "top of page 1": where titles, letterheads and issuers are

# --- normalisation --------------------------------------------------------------------------------------------------

ARABIC_DIGITS = {**{0x0660 + i: str(i) for i in range(10)}, **{0x06F0 + i: str(i) for i in range(10)}}
ARABIC_FOLD = {ord("أ"): "ا", ord("إ"): "ا", ord("آ"): "ا", ord("ى"): "ي", ord("ة"): "ه", ord("ـ"): None}


def fold(s: str) -> str:
	"""Lowercase, accents removed, Arabic letter variants and diacritics folded, digits ASCII, spaces collapsed."""
	s = unicodedata.normalize("NFKD", s.translate(ARABIC_DIGITS))
	s = "".join(c for c in s if unicodedata.category(c) != "Mn").translate(ARABIC_FOLD)
	s = s.replace("’", "'").replace("`", "'")
	return re.sub(r"[ \t]+", " ", s.lower())


# --- document types (extensible: config "doc_types" adds or overrides entries with the same key) ---------------------
# patterns: (weight, regex on folded text). A match in the top lines of page 1 counts +2 (titles, letterheads).
# fields: order of the name parts after the label; "person" | "issuer" | "title" | "date" | "month" | "year" | "period"
# required: fields without which the type label alone is not useful (then: label + scan time)

DOC_TYPES: list[dict] = [
	{
		"key": "id_card",
		"label": "Carte d'identité",
		"fields": ["person"],
		"mrz": ("I", "C"),
		"patterns": [
			(5, r"carte d'?identite"),
			(5, r"identitatskarte"),
			(5, r"identity card"),
			(4, r"carta d'?identita"),
			(5, r"(بطاقه|هويه) (ال)?(هويه|شخصيه)"),
			(3, r"\bpersonalausweis\b"),
		],
	},
	{
		"key": "passport",
		"label": "Passeport",
		"fields": ["person"],
		"mrz": ("P",),
		"patterns": [
			(5, r"\bpasseport\b"),
			(5, r"\bpassport\b"),
			(5, r"\breisepass\b"),
			(4, r"\bpassaporto\b"),
			(5, r"جواز (ال)?سفر"),
		],
	},
	{
		"key": "residence_permit",
		"label": "Permis de séjour",
		"fields": ["person"],
		"mrz": ("A", "I", "R"),
		"patterns": [
			(5, r"permis de sejour"),
			(5, r"titre de sejour"),
			(5, r"livret pour etrangers"),
			(5, r"auslanderausweis"),
			(5, r"aufenthaltsbewilligung"),
			(4, r"autorisation de sejour"),
			(4, r"autorisation d'etablissement"),
			(4, r"niederlassungsbewilligung"),
			(5, r"residence permit"),
			(4, r"aufenthaltstitel"),
			(5, r"(تصريح|اذن|بطاقه) (ال)?اقامه"),
		],
	},
	{
		"key": "driving_licence",
		"label": "Permis de conduire",
		"fields": ["person"],
		"patterns": [
			(5, r"permis de conduire"),
			(5, r"fuhrerausweis"),
			(5, r"fuhrerschein"),
			(5, r"driving licen[cs]e"),
			(5, r"driver'?s licen[cs]e"),
			(4, r"licenza di condurre"),
			(5, r"رخصه (ال)?(قياده|سياقه)"),
		],
	},
	{
		"key": "invoice",
		"label": "Facture",
		"fields": ["issuer", "month"],
		"required": ["issuer"],
		"patterns": [
			(4, r"\bfacture\b"),
			(4, r"\brechnung\b"),
			(4, r"\binvoice\b"),
			(2, r"date de facture"),
			(2, r"rechnungsdatum"),
			(2, r"invoice date"),
			(
				2,
				r"total a payer|montant a payer|zu bezahlen|"
				r"amount due|total due",
			),
			(1, r"\btva\b|\bmwst\b|\bvat\b"),
			(1, r"payable jusqu|zahlbar bis|due date|echeance"),
			(4, r"فاتوره"),
		],
	},
	{
		"key": "receipt",
		"label": "Reçu",
		"fields": ["issuer", "date"],
		"required": ["issuer"],
		"patterns": [
			(5, r"\brecu\b|\bquittance\b"),
			(5, r"\bquittung\b|\bkassenbon\b|\bbeleg\b"),
			(5, r"\breceipt\b"),
			(5, r"\bايصال\b|\bوصل\b"),
			(1, r"\btotal\b"),
			(1, r"\bcash\b|\bespeces\b|\bbar\b|carte de credit"),
		],
	},
	{
		"key": "bank_statement",
		"label": "Relevé bancaire",
		"fields": ["issuer", "month"],
		"required": ["issuer"],
		"patterns": [
			(5, r"releve de compte|extrait de compte|releve bancaire"),
			(5, r"kontoauszug"),
			(5, r"(account|bank) statement"),
			(
				2,
				r"solde (initial|final|d'ouverture)|"
				r"(opening|closing) balance|(anfangs|schluss)saldo",
			),
			(5, r"كشف (ال)?حساب"),
		],
	},
	{
		"key": "insurance",
		"label": "Assurance",
		"fields": ["issuer", "year"],
		"required": ["issuer"],
		"patterns": [
			(4, r"police d'assurance|contrat d'assurance|attestation d'assurance"),
			(2, r"\bassurance\b"),
			(4, r"versicherungspolice|versicherungsnachweis"),
			(2, r"versicherung"),
			(4, r"insurance (policy|certificate)"),
			(2, r"\binsurance\b"),
			(2, r"\bprime\b|\bpramie\b|premium"),
			(4, r"(وثيقه|بوليصه) (ال)?تامين"),
			(2, r"تامين"),
		],
	},
	{
		"key": "medical",
		"label": "Document médical",
		"fields": ["issuer", "date"],
		"patterns": [
			(4, r"certificat medical|ordonnance|rapport medical"),
			(4, r"arztzeugnis|arztbericht|rezept\b"),
			(4, r"medical (certificate|report)|prescription"),
			(2, r"\bdocteur\b|\bdr\.? med\b|\bmedecin\b"),
			(2, r"\bpatient(e)?\b|\bdiagnos"),
			(2, r"\bhopital\b|\bclinique\b|\bspital\b|\bklinik\b|hospital"),
			(4, r"(تقرير|شهاده) طبي"),
			(2, r"\bطبيب\b|مستشفى"),
		],
	},
	{
		"key": "employment_contract",
		"label": "Contrat de travail",
		"fields": ["issuer", "date"],
		"patterns": [
			(6, r"contrat de travail"),
			(6, r"arbeitsvertrag"),
			(6, r"employment (contract|agreement)"),
			(2, r"\bemploye(e|ur)\b|\barbeit(geber|nehmer)\b|\bemployer\b|\bemployee\b"),
			(2, r"delai de conge|kundigungsfrist|notice period"),
			(6, r"عقد (ال)?عمل"),
		],
	},
	{
		"key": "salary_statement",
		"label": "Fiche de salaire",
		"fields": ["period"],
		"patterns": [
			(6, r"fiche de (salaire|paie)|bulletin de (salaire|paie)|decompte de salaire"),
			(6, r"lohnabrechnung|gehaltsabrechnung|lohnausweis monat"),
			(6, r"pay ?slip|salary statement"),
			(2, r"salaire (brut|net)|(brutto|netto)lohn|(gross|net) (salary|pay)"),
			(1, r"\bavs\b|\bahv\b|\balv\b|\bac\b"),
			(6, r"(كشف|قسيمه) (ال)?(راتب|اجر)"),
		],
	},
	{
		"key": "salary_certificate",
		"label": "Certificat de salaire",
		"fields": ["year"],
		"patterns": [
			(7, r"certificat de salaire"),
			(7, r"\blohnausweis\b"),
			(5, r"salary certificate"),
			(2, r"formulaire 11\b|formular 11\b"),
		],
	},
	{
		"key": "tax",
		"label": "Document fiscal",
		"fields": ["issuer", "year"],
		"patterns": [
			(5, r"declaration d'impots?|bordereau d'impots?|avis de taxation|decision de taxation"),
			(5, r"steuererklarung|steuerrechnung|veranlagungsverfugung"),
			(5, r"tax (return|assessment)"),
			(2, r"administration fiscale|steueramt|steuerverwaltung|periode fiscale|steuerperiode"),
			(2, r"\bimpots?\b|\bsteuern?\b"),
			(5, r"(اقرار|اشعار) ضريبي"),
			(2, r"ضريبه|الضرائب"),
		],
	},
	{
		"key": "school",
		"label": "Attestation scolaire",
		"fields": ["year"],
		"patterns": [
			(6, r"attestation (scolaire|de scolarite|d'etudes)|certificat de scolarite"),
			(6, r"schulbestatigung|schulbescheinigung|immatrikulationsbestatigung"),
			(5, r"school certificate|certificate of enrolment|enrollment certificate"),
			(2, r"annee scolaire|schuljahr|school year|semestre|\becole\b|\bschule\b|\bschool\b"),
			(6, r"شهاده مدرسيه|شهاده (ال)?(تسجيل|قيد)"),
			(2, r"(العام|السنه) الدراسي|مدرسه"),
		],
	},
	{
		"key": "school_report",
		"label": "Bulletin scolaire",
		"fields": ["year"],
		"patterns": [
			(6, r"bulletin (scolaire|de notes)|carnet de notes"),
			(6, r"\bzeugnis\b|schulzeugnis"),
			(5, r"school report|report card|transcript"),
			(6, r"كشف (ال)?(علامات|درجات)"),
		],
	},
	{
		"key": "diploma",
		"label": "Diplôme",
		"fields": ["person", "year"],
		"patterns": [
			(6, r"\bdiplome\b|certificat federal|maturite"),
			(6, r"\bdiplom\b|fahigkeitszeugnis"),
			(5, r"\bdiploma\b|\bdegree\b"),
			(6, r"\bدبلوم\b|شهاده (ال)?تخرج"),
		],
	},
	{
		# An appointment card or letter (D-195): named by its kind ("Rendez-vous chez le dentiste") and the person concerned.
		"key": "appointment",
		"label": "Rendez-vous",
		"fields": ["person"],
		"required": ["person"],
		"patterns": [
			(4, r"rendez-?vous|\brdv\b|\bconvocation\b"),
			(4, r"\bappointments?\b"),
			(4, r"\btermin(e|bestatigung|karte|erinnerung)?\b"),
			(4, r"موعد|مواعيد"),
			(2, r"en cas d'empechement|annul|\bcancel|absagen|verhinderung|الغاء"),
			(2, r"(?<!\d)\d{1,2} ?h ?\d{2}(?!\d)|(?<!\d)\d{1,2}:\d{2}(?!\d)"),
		],
	},
	{
		"key": "letter",
		"label": "Courrier",
		"fields": ["issuer", "title", "date"],
		"required": ["issuer"],
		"patterns": [
			(2, r"^\s*(objet|concerne|betreff|subject)\s*:"),
			(2, r"madame, monsieur|sehr geehrte|dear "),
			(2, r"veuillez agreer|salutations|freundlichen grussen|sincerely|regards"),
			(2, r"\w+, le \d{1,2}(er)? \w+ \d{4}"),
			(3, r"\bالموضوع\b"),
			(2, r"تحيه طيبه|مع (فائق )?الاحترام"),
		],
	},
]

# Kinds of appointment, for titles ("Rendez-vous chez le dentiste"). Specific kinds first; read on the practice's own lines.
CATEGORIES = (
	(
		"dentist",
		r"dentaire|dentiste|dental|dentist|zahnarzt|zahnmedizin|zahnklinik|orthodont|hygieniste dentaire|اسنان",
	),
	("paediatrician", r"pediatr|paediatr|kinderarzt|kinderarztin|kinderpraxis|طب الاطفال|طبيب الاطفال"),
	("eye", r"ophtalm|ophthalm|augenarzt|augenklinik|eye (clinic|doctor)|طب العيون|طبيب العيون"),
	("physio", r"physioth|physio\b|kinesither|kinesi|osteopath|ergoth|علاج طبيعي"),
	("gynaecologist", r"gyneco|gynaeco|gyneko|frauenarzt|maternite|sage-femme|midwife|hebamme|نسائيه"),
	("imaging", r"radiolog|imagerie|\birm\b|\bmri\b|mammograph|echograph|ultrasound|rontgen|اشعه"),
	("lab", r"laboratoire|laboratory|labor\b|prise de sang|blood test|blutentnahme|مختبر|تحاليل"),
	("vet", r"veterinaire|veterinary|tierarzt|tierklinik|vet clinic|بيطري"),
	("hairdresser", r"coiffeur|coiffure|salon de coiffure|friseur|hair ?salon|hairdresser|barber|حلاق"),
	("optician", r"opticien|optiker|optician|نظارات"),
	("school", r"\becole\b|college|lycee|schule|\bschool\b|enseignant|teacher|lehrer|مدرسه"),
	(
		"doctor",
		r"medecin|cabinet medical|centre medical|permanence medicale|\bmedical\b|arztpraxis|hausarzt|\barzt\b|"
		r"\bclinic\b|surgery|doctor|طبيب|عياده",
	),
)
CATEGORY_RX = [(k, re.compile(p)) for k, p in CATEGORIES]
CATEGORY_TITLES = {
	"dentist": {"fr": "Rendez-vous chez le dentiste", "en": "Dentist appointment", "ar": "موعد طبيب الأسنان"},
	"paediatrician": {
		"fr": "Rendez-vous chez le pédiatre",
		"en": "Paediatrician appointment",
		"ar": "موعد طبيب الأطفال",
	},
	"eye": {
		"fr": "Rendez-vous chez l’ophtalmologue",
		"en": "Eye doctor appointment",
		"ar": "موعد طبيب العيون",
	},
	"physio": {
		"fr": "Rendez-vous de physiothérapie",
		"en": "Physiotherapy appointment",
		"ar": "موعد العلاج الطبيعي",
	},
	"gynaecologist": {
		"fr": "Rendez-vous chez le gynécologue",
		"en": "Gynaecologist appointment",
		"ar": "موعد طبيبة النساء",
	},
	"imaging": {"fr": "Rendez-vous de radiologie", "en": "Imaging appointment", "ar": "موعد الأشعة"},
	"lab": {"fr": "Rendez-vous au laboratoire", "en": "Lab appointment", "ar": "موعد المختبر"},
	"vet": {"fr": "Rendez-vous chez le vétérinaire", "en": "Vet appointment", "ar": "موعد الطبيب البيطري"},
	"hairdresser": {
		"fr": "Rendez-vous chez le coiffeur",
		"en": "Hairdresser appointment",
		"ar": "موعد الحلاقة",
	},
	"optician": {
		"fr": "Rendez-vous chez l’opticien",
		"en": "Optician appointment",
		"ar": "موعد أخصائي البصريات",
	},
	"school": {"fr": "Rendez-vous à l’école", "en": "School appointment", "ar": "موعد المدرسة"},
	"doctor": {"fr": "Rendez-vous médical", "en": "Doctor's appointment", "ar": "موعد طبي"},
}


# Type labels in the interface languages (the person's language; recognition reads every language).
LABELS: dict[str, dict[str, str]] = {
	"id_card": {"en": "Identity card", "fr": "Carte d'identité", "ar": "بطاقة الهوية"},
	"passport": {"en": "Passport", "fr": "Passeport", "ar": "جواز السفر"},
	"residence_permit": {"en": "Residence permit", "fr": "Permis de séjour", "ar": "تصريح الإقامة"},
	"driving_licence": {"en": "Driving licence", "fr": "Permis de conduire", "ar": "رخصة القيادة"},
	"invoice": {"en": "Invoice", "fr": "Facture", "ar": "فاتورة"},
	"receipt": {"en": "Receipt", "fr": "Reçu", "ar": "إيصال"},
	"bank_statement": {"en": "Bank statement", "fr": "Relevé bancaire", "ar": "كشف حساب بنكي"},
	"insurance": {"en": "Insurance", "fr": "Assurance", "ar": "تأمين"},
	"medical": {"en": "Medical document", "fr": "Document médical", "ar": "مستند طبي"},
	"employment_contract": {"en": "Employment contract", "fr": "Contrat de travail", "ar": "عقد عمل"},
	"salary_statement": {"en": "Payslip", "fr": "Fiche de salaire", "ar": "كشف راتب"},
	"salary_certificate": {"en": "Salary certificate", "fr": "Certificat de salaire", "ar": "شهادة راتب"},
	"tax": {"en": "Tax document", "fr": "Document fiscal", "ar": "مستند ضريبي"},
	"school": {"en": "School certificate", "fr": "Attestation scolaire", "ar": "شهادة مدرسية"},
	"school_report": {"en": "School report", "fr": "Bulletin scolaire", "ar": "كشف علامات"},
	"diploma": {"en": "Diploma", "fr": "Diplôme", "ar": "دبلوم"},
	"letter": {"en": "Letter", "fr": "Courrier", "ar": "رسالة"},
	"appointment": {"en": "Appointment", "fr": "Rendez-vous", "ar": "موعد"},
}
AND = {"en": "and", "fr": "et", "ar": "و"}


def label(t: dict, lang: str, folded_lines: list[str] | None = None) -> str:
	if t["key"] == "appointment" and folded_lines is not None:
		kind = appointment_kind(folded_lines)
		if kind:
			return CATEGORY_TITLES[kind].get(lang) or CATEGORY_TITLES[kind]["en"]
	return (LABELS.get(t["key"]) or {}).get(lang) or t["label"]


def appointment_kind(folded_lines: list[str]) -> str | None:
	"""The kind of appointment (dentist, eye doctor…), read on the top lines first (the practice's letterhead)."""
	for lines in (folded_lines[:TOP_LINES], folded_lines):
		for key, rx in CATEGORY_RX:
			if any(rx.search(t) for t in lines):
				return key
	return None


# Issuers: display name -> folded regexes. Swiss companies and authorities (the defaults of this installation);
# config "issuers" adds more. A known issuer in the top lines of page 1 wins; otherwise the most mentioned one.
ISSUERS: dict[str, list[str]] = {
	"Swisscom": [r"\bswisscom\b"],
	"Salt": [r"\bsalt mobile\b", r"\bsalt\.ch\b"],
	"Sunrise": [r"\bsunrise\b"],
	"SIG": [r"services industriels de geneve", r"\bsig-ge\.ch\b"],
	"Serafe": [r"\bserafe\b"],
	"CFF": [r"\bcff\b", r"\bsbb\b"],
	"TPG": [r"transports publics genevois", r"\btpg\b"],
	"La Poste": [r"\bla poste\b", r"\bdie post\b", r"\bpost\.ch\b"],
	"PostFinance": [r"\bpostfinance\b"],
	"UBS": [r"\bubs\b"],
	"Raiffeisen": [r"\braiffeisen\b"],
	"BCGE": [r"\bbcge\b", r"banque cantonale de geneve"],
	"Banque Migros": [r"\bbanque migros\b", r"\bmigros bank\b"],
	"Revolut": [r"\brevolut\b"],
	"Yuh": [r"\byuh\b"],
	"Neon": [r"\bneon free\b"],
	"Migros": [r"\bmigros\b"],
	"Coop": [r"\bcoop\b"],
	"Manor": [r"\bmanor\b"],
	"IKEA": [r"\bikea\b"],
	"Digitec Galaxus": [r"\bdigitec\b", r"\bgalaxus\b"],
	"Apple": [r"\bapple\b"],
	"Amazon": [r"\bamazon\b"],
	"Groupe Mutuel": [r"groupe mutuel"],
	"Helsana": [r"\bhelsana\b"],
	"CSS": [r"\bcss (assurance|versicherung)\b"],
	"Assura": [r"\bassura\b"],
	"Swica": [r"\bswica\b"],
	"Visana": [r"\bvisana\b"],
	"Sanitas": [r"\bsanitas\b"],
	"Concordia": [r"\bconcordia\b"],
	"AXA": [r"\baxa\b"],
	"Allianz": [r"\ballianz\b"],
	"Generali": [r"\bgenerali\b"],
	"Zurich": [r"\bzurich (assurances?|versicherung|insurance)\b"],
	"La Mobilière": [r"\bmobiliere\b|\bmobiliar\b"],
	"Baloise": [r"\bbaloise\b"],
	"Vaudoise": [r"\bvaudoise\b"],
	"Helvetia": [r"\bhelvetia\b"],
	"Smile": [r"\bsmile\.direct\b"],
	"OCPM": [r"office cantonal de la population", r"\bocpm\b"],
	"SEM": [r"secretariat d'etat aux migrations", r"staatssekretariat fur migration"],
	"AFC Genève": [r"administration fiscale cantonale"],
	"AFC": [r"administration federale des contributions", r"eidgenossische steuerverwaltung"],
	"OCV": [r"office cantonal des vehicules"],
	"Ville de Genève": [r"\bville de geneve\b"],
	"État de Genève": [r"republique et canton de geneve", r"\betat de geneve\b"],
	"HUG": [r"hopitaux universitaires de geneve", r"\bhug\b"],
	"Hospice général": [r"hospice general"],
	"Caisse de compensation": [r"caisse (cantonale genevoise )?de compensation"],
	"Université de Genève": [r"universite de geneve", r"\bunige\b"],
}
LEGAL_FORM = re.compile(
	r"^(?P<n>[^\d,;:@]{2,45}?\b(?:SA|AG|S\.A\.|Sàrl|SARL|Sarl|S\.à r\.l\.|GmbH|Ltd|Inc\.?|"
	r"LLC|KG|Genossenschaft|Coopérative|Foundation|Fondation|Stiftung))\b(?:\s*\(.*?\))?\s*$"
)

# --- dates ----------------------------------------------------------------------------------------------------------

MONTHS = {
	**dict.fromkeys(
		["janvier", "january", "januar", "jan", "janv", "jänner", "janner", "يناير", "كانون الثاني"], 1
	),
	**dict.fromkeys(["fevrier", "february", "februar", "feb", "fev", "fevr", "فبراير", "شباط"], 2),
	**dict.fromkeys(["mars", "march", "marz", "mar", "مارس", "اذار"], 3),
	**dict.fromkeys(["avril", "april", "apr", "avr", "ابريل", "نيسان"], 4),
	**dict.fromkeys(["mai", "may", "مايو", "ايار"], 5),
	**dict.fromkeys(["juin", "june", "juni", "jun", "يونيو", "حزيران"], 6),
	**dict.fromkeys(["juillet", "july", "juli", "jul", "juil", "يوليو", "تموز"], 7),
	**dict.fromkeys(["aout", "august", "aug", "اغسطس", "اب"], 8),
	**dict.fromkeys(["septembre", "september", "sep", "sept", "سبتمبر", "ايلول"], 9),
	**dict.fromkeys(["octobre", "october", "oktober", "oct", "okt", "اكتوبر", "تشرين الاول"], 10),
	**dict.fromkeys(["novembre", "november", "nov", "نوفمبر", "تشرين الثاني"], 11),
	**dict.fromkeys(["decembre", "december", "dezember", "dec", "dez", "ديسمبر", "كانون الاول"], 12),
}
MONTH_RE = "|".join(sorted((re.escape(fold(m)) for m in MONTHS), key=len, reverse=True))
FOLDED_MONTHS = {fold(k): v for k, v in MONTHS.items()}
D_NUM = re.compile(r"(?<![\d.])(\d{1,2})[./-](\d{1,2})[./-](\d{4})(?![\d])")
D_ISO = re.compile(r"(?<!\d)(\d{4})-(\d{2})-(\d{2})(?!\d)")
D_TXT = re.compile(rf"(?<!\w)(\d{{1,2}})(?:er|\.|st|nd|rd|th)?\s+({MONTH_RE})\.?\s+(\d{{4}})(?!\d)")
D_TXT_US = re.compile(rf"(?<!\w)({MONTH_RE})\.?\s+(\d{{1,2}}),?\s+(\d{{4}})(?!\d)")
M_TXT = re.compile(rf"(?<!\w)({MONTH_RE})\.?\s+(\d{{4}})(?!\d)")
M_NUM = re.compile(r"(?<![\d./-])(\d{1,2})[./](\d{4})(?![\d./])")
YEAR_RANGE = re.compile(r"(?<!\d)((?:19|20)\d{2})\s*[-/]\s*((?:19|20)\d{2})(?!\d)")

EXCLUDE_CTX = re.compile(
	r"naissance|\bne(e)? le\b|geburt|birth|\bdob\b|ميلاد|expir|valable jusqu|valid (until|thru)|"
	r"gultig bis|ablauf|انتهاء|payable jusqu|zahlbar bis|due date|echeance|delai de paiement|"
	r"fallig|a payer avant|paiement au|debut des rapports|\bdes le\b|ab dem|start date|"
	r"entree en (fonction|vigueur)"
)
DOC_DATE_CTX = re.compile(
	r"date (de (la )?facture|d'emission|du document|de l'avis)|rechnungsdatum|invoice date|"
	r"\bdate\s*:|\bdatum\s*:|ausstellungsdatum|\w+, (le|den)\s*$|\ble\s*$|\bden\s*$|"
	r"بتاريخ|\bالتاريخ\b|\bتاريخ\s*:?$|fait a \w+|done at|geschehen"
)
PERIOD_CTX = re.compile(
	r"periode|period|zeitraum|mois\s*:?|monat\s*:?|\bmonth\b|salaire de|lohn (fur|im)|"
	r"releve du|du \d|vom \d|from \d|abrechnung|الفتره|عن شهر"
)


def _valid(y, m, d=1):
	try:
		return dt.date(int(y), int(m), int(d))
	except ValueError:
		return None


def find_dates(lines: list[str]) -> list[dict]:
	"""Every date with its kind (day/month), position and context class (doc/period/excluded/plain)."""
	out = []
	for i, ln in enumerate(lines):
		spans = []
		for rx, order, kind in (
			(D_ISO, "ymd", "day"),
			(D_NUM, "dmy", "day"),
			(D_TXT, "dMy", "day"),
			(D_TXT_US, "Mdy", "day"),
			(M_TXT, "My", "month"),
			(M_NUM, "my", "month"),
		):
			for m in rx.finditer(ln):
				if any(a <= m.start() < b for a, b in spans):
					continue
				g = m.groups()
				if order == "ymd":
					d = _valid(g[0], g[1], g[2])
				elif order == "dmy":
					d = _valid(g[2], g[1], g[0])
				elif order == "dMy":
					d = _valid(g[2], FOLDED_MONTHS[g[1]], g[0])
				elif order == "Mdy":
					d = _valid(g[2], FOLDED_MONTHS[g[0]], g[1])
				elif order == "My":
					d = _valid(g[1], FOLDED_MONTHS[g[0]])
				else:
					d = _valid(g[1], g[0])
				if not d:
					continue
				spans.append((m.start(), m.end()))
				before = ln[max(0, m.start() - 45) : m.start()]
				ctx = ("excluded" if EXCLUDE_CTX.search(before) else "doc" if DOC_DATE_CTX.search(before)
                       else "period" if PERIOD_CTX.search(before) else "plain")  # fmt: skip
				out.append({"date": d, "kind": kind, "line": i, "ctx": ctx})
	return out


def pick_date(dates: list[dict], scanned: dt.date, want: str) -> dt.date | None:
	"""want: day | month | period | year. Only an unambiguous date: labelled first, else the single candidate."""
	ok = [d for d in dates if d["ctx"] != "excluded" and dt.date(1950, 1, 1) <= d["date"]
          <= scanned + dt.timedelta(days=60)]  # fmt: skip
	if not ok:
		return None
	order = ("period", "doc") if want == "period" else ("doc", "period")
	for ctx in order:
		c = {(d["date"].year, d["date"].month) if want in ("month", "period") else d["date"] for d in ok
             if d["ctx"] == ctx and (want != "day" or d["kind"] == "day")}  # fmt: skip
		if len(c) == 1:
			v = c.pop()
			return dt.date(v[0], v[1], 1) if isinstance(v, tuple) else v
		if len(c) > 1 and ctx == "period" and want in ("month", "period"):
			# one range on one line ("15.10.2026 - 14.11.2026"): its start month; several period lines: ambiguous
			per = [d for d in ok if d["ctx"] == "period"]
			if len({d["line"] for d in per}) == 1 and len(per) == 2:
				start = min(d["date"] for d in per)
				return dt.date(start.year, start.month, 1)
	plain = {d["date"] if want == "day" else (d["date"].year, d["date"].month) for d in ok
             if d["ctx"] == "plain" and (want != "day" or d["kind"] == "day")}  # fmt: skip
	if len(plain) == 1:
		v = plain.pop()
		return dt.date(v[0], v[1], 1) if isinstance(v, tuple) else v
	return None


def pick_year(folded: str, dates: list[dict], scanned: dt.date) -> str | None:
	"""A school or fiscal year: an explicit year range ("2025-2026", also reversed by RTL OCR) or one labelled year."""
	ranges = {tuple(sorted((int(a), int(b)))) for a, b in YEAR_RANGE.findall(folded)}
	ranges = {r for r in ranges if r[1] - r[0] == 1 and 1950 <= r[0] <= scanned.year + 1}
	if len(ranges) == 1:
		a, b = ranges.pop()
		return f"{a}-{b}"
	m = {int(y) for y in re.findall(r"(?:annee|periode fiscale|steuer(?:jahr|periode)|tax year|jahr|year|"
                                    r"العام|السنه)\s*:?\s*((?:19|20)\d{2})(?!\d)", folded)}  # fmt: skip
	m = {y for y in m if 1950 <= y <= scanned.year + 1}
	if len(m) == 1:
		return str(m.pop())
	d = pick_date(dates, scanned, "day") or pick_date(dates, scanned, "month")
	return str(d.year) if d else None


# --- MRZ (ICAO 9303): names only, accepted when the check digits validate the read ----------------------------------


def _cd(s: str) -> str:
	w, t = (7, 3, 1), 0
	for i, ch in enumerate(s):
		v = int(ch) if ch.isdigit() else (ord(ch) - 55 if "A" <= ch <= "Z" else 0)
		t += v * w[i % 3]
	return str(t % 10)


def _variants(line: str) -> list[str]:
	"""OCR renders some 7s as "/" and sometimes adds a "/" before a 7: try both readings (the check digits decide)."""
	out = [""]
	for ch in line[:60]:
		if ch == "/" and len(out) <= 16:
			out = [o + r for o in out for r in ("7", "")]
		else:
			out = [o + ch for o in out]
	return out


def _fit(c: str) -> str:
	"""Filler runs may be one or two "<" short or long: normalise a line to its format's length."""
	for n in (30, 36, 44):
		if len(c) != n and abs(len(c) - n) <= 2 and c.endswith("<<"):
			return c[:n] if len(c) > n else c + "<" * (n - len(c))
	return c


def read_mrz(raw_lines: list[str]) -> dict | None:
	"""{"code", "surname", "given"} from a TD1/TD2/TD3 zone whose check digits pass (at least two of them)."""
	rows = []
	for ln in raw_lines:
		c = re.sub(r"\s+", "", ln).upper().replace("«", "<")
		if re.fullmatch(r"[A-Z0-9</]{28,48}", c) and c.count("<") >= 2:
			rows.append([_fit(v) for v in _variants(c)])
	for i in range(len(rows)):
		for a in rows[i]:
			for b in rows[i + 1] if i + 1 < len(rows) else []:
				if len(a) == 44 and len(b) == 44 and a[0] == "P":  # TD3 passport
					if sum([_cd(b[0:9]) == b[9], _cd(b[13:19]) == b[19], _cd(b[21:27]) == b[27]]) >= 2:
						return _mrz_name("P", a[5:])
				if len(a) == 36 and len(b) == 36:  # TD2
					if sum([_cd(b[0:9]) == b[9], _cd(b[13:19]) == b[19], _cd(b[21:27]) == b[27]]) >= 2:
						return _mrz_name(a[0], a[5:])
				for c in rows[i + 2] if i + 2 < len(rows) else []:
					if len(a) == 30 and len(b) == 30 and len(c) == 30:  # TD1: number, dates, name lines
						if sum([_cd(a[5:14]) == a[14], _cd(b[0:6]) == b[6], _cd(b[8:14]) == b[14]]) >= 2:
							return _mrz_name(a[0], c)
	return None


def _mrz_name(code: str, field: str) -> dict | None:
	sur, _, giv = field.strip("<").partition("<<")
	sur, giv = sur.replace("<", " ").strip(), giv.replace("<", " ").strip()
	if not sur or not re.fullmatch(r"[A-Z ]+", sur + " " + giv) or len(sur) < 2:
		return None
	return {"code": code, "surname": sur, "given": giv}


# --- people ---------------------------------------------------------------------------------------------------------

PARTICLES = {
	"de",
	"du",
	"des",
	"la",
	"le",
	"van",
	"von",
	"der",
	"den",
	"di",
	"da",
	"dos",
	"das",
	"del",
	"della",
}


def nice_case(s: str) -> str:
	"""Upper-case names from the MRZ or a card in title case ("DU PONT" -> "Du Pont"); mixed case kept."""
	if s != s.upper():
		return s
	words = []
	for i, w in enumerate(s.lower().split()):
		w = "-".join(p[:1].upper() + p[1:] for p in w.split("-"))
		words.append(w.lower() if i and w.lower() in PARTICLES else w)
	return " ".join(words)


def visual_spelling(name: str, raw_text: str) -> str:
	"""The MRZ drops accents (MÜLLER -> MULLER): use the visual zone's accented spelling of a word when one exists."""
	words: dict[str, str] = {}
	for w in re.findall(r"[^\W\d_][^\W\d_'-]*", raw_text):
		if not w.isascii():
			words.setdefault(fold(w), w)
	return " ".join(words.get(fold(w), w) for w in name.split())


def known_person(folded_lines: list[str], people: list[str]) -> str | None:
	"""A configured person (at least two words) whose words all appear as whole words within five consecutive lines:
	"Marie Testeur", "TESTEUR, Marie", or a card's "Nom: TESTEUR" / "Prénom: MARIE". Exactly one person or none."""
	found = []
	for p in people:
		toks = fold(p).split()
		if len(toks) < 2:
			continue
		rx = [re.compile(r"(?<!\w)" + re.escape(t) + r"(?!\w)") for t in toks]
		for i in range(len(folded_lines)):
			window = "\n".join(folded_lines[i : i + 5])
			if all(r.search(window) for r in rx):
				found.append(p)
				break
	return found[0] if len(found) == 1 else None


# --- issuers --------------------------------------------------------------------------------------------------------


def find_issuer(lines: list[str], folded_lines: list[str], issuers: dict[str, list[str]]) -> str | None:
	top = "\n".join(folded_lines[:TOP_LINES])
	allf = "\n".join(folded_lines)
	top_hits = {n for n, rxs in issuers.items() if any(re.search(rx, top) for rx in rxs)}
	if len(top_hits) == 1:
		return top_hits.pop()
	counts = {n: sum(len(re.findall(rx, allf)) for rx in rxs) for n, rxs in issuers.items()}
	counts = {n: c for n, c in counts.items() if c}
	if counts:
		best = sorted(counts.items(), key=lambda x: -x[1])
		if len(best) == 1 or best[0][1] > best[1][1]:
			return best[0][0]
		return None
	# an unknown company: a legal-form name in the letterhead, repeated in the document (not the addressee's)
	cands = set()
	for ln in lines[:TOP_LINES]:
		m = LEGAL_FORM.match(ln.strip())
		if m and len(m["n"].split()) <= 6:
			cands.add(m["n"].strip())
	cands = {c for c in cands if allf.count(fold(c)) >= 2}
	return cands.pop() if len(cands) == 1 else None


def find_title(lines: list[str]) -> str | None:
	for ln in lines[:40]:
		m = re.match(r"^\s*(?:objet|concerne|betreff|subject|re|الموضوع)\s*:\s*(.{3,70})$", ln, re.I)
		if m:
			return m[1].strip(" .")
	return None


# --- safety filter for name components ------------------------------------------------------------------------------

SENSITIVE = re.compile(
	r"\d{5,}|\d{3}[ .]\d{4}[ .]\d{4}|\bCH\d{2}\b|\b[A-Z]{2}\d{2}(?: ?[A-Z0-9]{4}){2,}|<|@|"
	r"\b756\.|\+\d{2}|\b[A-Z0-9]{2,}\d[A-Z0-9]{5,}\b"
)


def safe(component: str) -> str | None:
	c = unicodedata.normalize("NFC", component)
	c = "".join(ch for ch in c if unicodedata.category(ch) not in ("Cc", "Cf", "Cs", "Co"))
	c = re.sub(r"[/\\:*?\"|]+", "-", c)
	c = re.sub(r"\s+", " ", c).strip(" -.")
	if not c or SENSITIVE.search(c):
		return None
	return c[:60]


# --- main -----------------------------------------------------------------------------------------------------------


def classify(text: str, doc_types: list[dict]) -> tuple[dict | None, list[tuple[int, str]]]:
	pages = text.split("\f")
	first_top = "\n".join(fold(ln) for ln in [l for l in pages[0].splitlines() if l.strip()][:TOP_LINES])
	folded = fold(text)
	scores = []
	for t in doc_types:
		s = 0
		for w, rx in t["patterns"]:
			if re.search(rx, folded, re.M):
				s += w + (2 if re.search(rx, first_top, re.M) else 0)
		scores.append((s, t["key"]))
	scores.sort(reverse=True)
	best = scores[0] if scores else (0, None)
	second = scores[1][0] if len(scores) > 1 else 0
	if best[0] >= MIN_SCORE and best[0] - second >= MIN_MARGIN:
		return next(t for t in doc_types if t["key"] == best[1]), scores[:3]
	return None, scores[:3]


def merged_types(conf: dict) -> list[dict]:
	types = {t["key"]: t for t in DOC_TYPES}
	for t in conf.get("doc_types") or []:
		if t.get("key") and t.get("label") and t.get("patterns"):
			types[t["key"]] = {**types.get(t["key"], {}), **t,
                               "patterns": [tuple(p) for p in t["patterns"]]}  # fmt: skip
	return list(types.values())


GENERIC_TYPES = {
	"letter",
	"tax",
	"insurance",
	"medical",
}  # vague labels: a clear document title is more useful


def _finish(
	parts: list[str], scanned_at: dt.datetime, info: dict, alternates: bool = True
) -> tuple[str, dict]:
	name = " - ".join(parts)[:150].rstrip(" -.") + ".pdf"
	# disambiguators for a name already taken in the folder: the scan date, then the scan time
	info["alternates"] = [" - ".join(parts + [scanned_at.strftime("%Y-%m-%d")])[:150] + ".pdf",
                          " - ".join(parts + [scanned_at.strftime("%Y-%m-%d %H-%M-%S")])[:150] + ".pdf"] if alternates else []  # fmt: skip
	return name, info


def title_name(
	layout: dict | None,
	lines: list[str],
	folded_lines: list[str],
	dates: list[dict],
	scanned: dt.date,
	issuers: dict,
	lang: str = "fr",
) -> tuple[list[str] | None, dict]:
	"""Name parts from the document's own title: [issuer] - [subject] - [heading (et second document)] [- date].
	None without a reliable subject or heading. Values are only ever copied from the page, never composed."""
	if not layout:
		return None, {"title": "no layout"}
	tp = titles.title_parts(layout)
	info = {"slip_pages": tp.get("slips", 0)}
	if not tp.get("primary"):
		return None, {**info, "title": "no primary page"}
	subj = safe(tp["subject"] or "")
	head = safe(tp["heading"] or "")
	second = safe(tp["second"] or "")
	if not subj and not head:
		return None, {**info, "title": "no reliable heading or subject"}
	first = layout["pages"][tp["primary"][0]]
	issuer = (
		titles.known_issuer(first, issuers, fold)
		or find_issuer(lines, folded_lines, issuers)
		or safe(tp["org"] or "")
		or safe(tp["header"] or "")
	)
	body = []
	for v in (subj, head):
		if v and not any(fold(v) in fold(b) or fold(b) in fold(v) for b in body):
			body.append(v)
	if head and second and fold(second) != fold(head):
		body[-1] = f"{body[-1]} {AND.get(lang, 'et')} {second}" if body[-1] == head else body[-1]
	if issuer and body and fold(issuer) in fold(body[0]):
		issuer = None
	parts = ([issuer] if issuer else []) + body
	if not re.search(r"(?<!\d)(19|20)\d{2}(?!\d)", " ".join(parts)):
		d = pick_date(dates, scanned, "day")
		if d:
			parts.append(d.isoformat())
	info["title_parts"] = [k for k, v in (("issuer", issuer), ("subject", subj), ("heading", head),
                                           ("second", second)) if v]  # fmt: skip
	return parts, info


def name_for(
	text: str, scanned_at: dt.datetime, conf: dict | None = None, layout: dict | None = None, lang: str = "fr"
) -> tuple[str | None, dict]:
	"""`lang`: the language of the type labels (en, fr, ar); the document's own words are kept as printed."""
	conf = conf or {}
	if len(re.sub(r"\W", "", text)) < 20:
		return None, {"result": "fallback", "reason": "no text"}
	# supporting pages (payment slips, near-empty pages) do not take part in classification
	pages = text.split("\f")
	if layout and len(layout.get("pages") or []) == len(pages):
		keep = [pg for pg, lp in zip(pages, layout["pages"]) if titles.page_role(lp) == "primary"]
		if keep:
			text = "\f".join(keep)
	types = merged_types(conf)
	t, scores = classify(text, types)
	info: dict = {"scores": [[s, k] for s, k in scores]}
	raw_lines = [ln for ln in text.splitlines()]
	lines = [ln.strip() for ln in raw_lines if ln.strip()]
	folded_lines = [fold(ln) for ln in lines]
	folded = "\n".join(folded_lines)
	mrz = read_mrz(raw_lines)
	if t is None and mrz:  # a valid MRZ alone identifies a travel or identity document
		key = {"P": "passport"}.get(mrz["code"], "id_card")
		if not re.search("|".join(r for _, r in next(x for x in types if x["key"] == "residence_permit")["patterns"]),
                         folded):  # fmt: skip
			t = next(x for x in types if x["key"] == key)
			info["by"] = "mrz"
	scanned = scanned_at.date()
	dates = find_dates(folded_lines)
	issuers = {**ISSUERS, **(conf.get("issuers") or {})}
	titled, tinfo = (None, {}) if conf.get("titles") is False else title_name(layout, lines, folded_lines, dates,
                                                                               scanned, issuers, lang)  # fmt: skip
	info.update(tinfo)
	if t is None:
		if titled:
			info.update(result="titled", type="title", fields=info.get("title_parts", []))
			return _finish(titled, scanned_at, info)
		info.update(result="fallback", reason="type uncertain, " + tinfo.get("title", "no title"))
		return None, info
	info["type"] = t["key"]
	found: dict[str, str] = {}
	for f in t["fields"]:
		v = None
		if f == "person":
			if mrz:
				v = nice_case(visual_spelling(f"{mrz['given']} {mrz['surname']}".strip(), text))
				info["person_from"] = "mrz"
			else:
				v = known_person(folded_lines, conf.get("known_people") or [])
				if v:
					info["person_from"] = "known_people"
		elif f == "issuer":
			v = find_issuer(lines, folded_lines, issuers)
		elif f == "title":
			v = find_title(lines)
		elif f in ("date", "month", "period"):
			d = pick_date(dates, scanned, {"date": "day", "month": "month", "period": "period"}[f])
			v = d and (d.isoformat() if f == "date" else d.strftime("%Y-%m"))
		elif f == "year":
			v = pick_year(folded, dates, scanned)
		if v and (v := safe(v)):
			found[f] = v
	if t["key"] == "appointment" and "person" in found and info.get("person_from") != "mrz":
		found["person"] = found["person"].split()[
			0
		]  # "Rendez-vous chez le dentiste - Mia", as Agenda's title
	info["fields"] = sorted(found)
	missing_required = [f for f in t.get("required", []) if f not in found]
	parts = [label(t, lang, folded_lines)] + [found[f] for f in t["fields"] if f in found]
	complete = not missing_required and len(parts) > 1
	if titled and (t["key"] in GENERIC_TYPES or not complete):
		info.update(result="titled", fields=info.get("title_parts", []))
		return _finish(titled, scanned_at, info)
	if not complete:
		info["result"] = "type-only"  # the type is certain, the details are not: label + scan time
		return _finish(
			[label(t, lang, folded_lines), scanned_at.strftime("Scan %Y-%m-%d %H-%M-%S")],
			scanned_at,
			info,
			False,
		)
	info["result"] = "named"
	return _finish(parts, scanned_at, info)
