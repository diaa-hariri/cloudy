// Quick entry for Basket, Agenda and Tempo (D-190, design 03-interactions-et-saisie): a sentence typed as one
// speaks becomes structured fields, by simple rules, on the device. No AI and nothing sent anywhere; what is not
// recognised stays in the title. English, French and Arabic are read whatever the interface language. The same
// rules exist in the iPhone app and both are checked against tests/quick-entry/vectors.json.
// Dates are plain calendar values ("2026-12-21"), times "14:00": the caller adds the time zone.

export type Unit = 'g' | 'kg' | 'l' | 'cl' | 'ml' | 'pc'
export interface BasketItem { name: string; quantity: number | null; unit: Unit | null }
export interface Person { id: string; name: string }
export interface AgendaDraft {
  title: string
  date: string | null
  time: string | null
  location: string | null
  people: string[] // account ids; 'me' for the author
  /** Something needs a confirmation before saving: no day, or a day/month order that reads both ways. */
  ambiguous: ('date' | 'order')[]
}
export type Freq = 'daily' | 'weekly' | 'monthly' | 'yearly'
export interface TempoDraft {
  title: string
  due: string | null
  repeat: { freq: Freq; interval: number } | null
  amount: number | null
  currency: string | null
  remindDays: number[] | null
}

// --- text helpers ---------------------------------------------------------------------------------------------

const ARABIC_DIGITS = /[٠-٩۰-۹]/g
function westernDigits(s: string) {
  return s.replace(ARABIC_DIGITS, (d) => String('٠١٢٣٤٥٦٧٨٩'.indexOf(d) >= 0 ? '٠١٢٣٤٥٦٧٨٩'.indexOf(d) : '۰۱۲۳۴۵۶۷۸۹'.indexOf(d)))
}
// Same length as its NFC input for Latin and Arabic text, so match positions apply to the original.
function fold(s: string) {
  return s.normalize('NFD').replace(/[\u0300-\u036f]/g, '').normalize('NFC').toLowerCase()
}
function tidy(s: string) {
  return s.replace(/\s+/g, ' ').replace(/^[\s,;:—–-]+|[\s,;:—–-]+$/g, '').trim()
}
function capitalise(s: string) {
  return s ? s[0]!.toLocaleUpperCase() + s.slice(1) : s
}
const pad = (n: number) => String(n).padStart(2, '0')
const iso = (d: Date) => `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`
function day(y: number, m: number, d: number): Date | null {
  const v = new Date(y, m, d)
  return v.getMonth() === m && v.getDate() === d ? v : null
}
function addDays(d: Date, n: number) {
  return new Date(d.getFullYear(), d.getMonth(), d.getDate() + n)
}
function today(now: Date) {
  return new Date(now.getFullYear(), now.getMonth(), now.getDate())
}

// Words, folded (no accents, lower case). Arabic letters fold to themselves.
const MONTHS: Record<string, number> = {}
;[
  ['january jan janvier janv', 0], ['february feb fevrier fevr fev', 1], ['march mar mars', 2], ['april apr avril avr', 3],
  ['may mai', 4], ['june jun juin', 5], ['july jul juillet juil', 6], ['august aug aout', 7],
  ['september sep sept septembre', 8], ['october oct octobre', 9], ['november nov novembre', 10], ['december dec decembre', 11],
  ['يناير كانون الثاني جانفي', 0], ['فبراير شباط فيفري', 1], ['مارس آذار', 2], ['أبريل ابريل نيسان أفريل', 3], ['مايو أيار ماي', 4],
  ['يونيو حزيران جوان', 5], ['يوليو تموز جويلية', 6], ['أغسطس اغسطس آب أوت', 7], ['سبتمبر أيلول', 8], ['أكتوبر اكتوبر تشرين الأول', 9],
  ['نوفمبر تشرين الثاني', 10], ['ديسمبر كانون الأول', 11],
].forEach(([words, m]) => (words as string).split(' ').forEach((w) => (MONTHS[w] = m as number)))
const WEEKDAYS: Record<string, number> = {}
;[
  // Full names only: short forms ("sam", "mar") are also first names and words.
  ['sunday dimanche الأحد الاحد', 0], ['monday lundi الاثنين الإثنين', 1], ['tuesday mardi الثلاثاء', 2],
  ['wednesday mercredi الأربعاء الاربعاء', 3], ['thursday jeudi الخميس', 4], ['friday vendredi الجمعة', 5],
  ['saturday samedi السبت', 6],
].forEach(([words, d]) => (words as string).split(' ').forEach((w) => (WEEKDAYS[w] = d as number)))
const MONTH_RE = Object.keys(MONTHS).sort((a, b) => b.length - a.length).join('|')
const WEEKDAY_RE = Object.keys(WEEKDAYS).sort((a, b) => b.length - a.length).join('|')

// --- Basket ---------------------------------------------------------------------------------------------------

const UNITS: Record<string, Unit> = {
  g: 'g', gr: 'g', gramme: 'g', grammes: 'g', gram: 'g', grams: 'g', غ: 'g', غرام: 'g',
  kg: 'kg', kilo: 'kg', kilos: 'kg', كغ: 'kg', كيلو: 'kg',
  l: 'l', litre: 'l', litres: 'l', liter: 'l', liters: 'l', لتر: 'l',
  cl: 'cl', ml: 'ml', مل: 'ml',
  pc: 'pc', pcs: 'pc', piece: 'pc', pieces: 'pc', pièce: 'pc', pièces: 'pc', قطعة: 'pc',
}
const UNIT_RE = Object.keys(UNITS).sort((a, b) => b.length - a.length).join('|')
const NUM = String.raw`\d+(?:[.,]\d+)?`

/** "café, 6 yaourts et 2 L lait d'avoine" → Café · Yaourts × 6 · Lait d'avoine 2 L. */
export function parseItems(text: string): BasketItem[] {
  const parts = westernDigits(text.normalize('NFC'))
    .split(/(?<!\d),|,(?!\d)|[;\n،؛]|\s+(?:et|and|und|y|e)\s+|\s+و\s*(?=\S)/i)
    .map(tidy)
    .filter(Boolean)
  return parts.map(parseItem).filter((i): i is BasketItem => !!i)
}

function num(s: string) {
  return Number(s.replace(',', '.'))
}

function parseItem(part: string): BasketItem | null {
  let s = part
  let quantity: number | null = null
  let unit: Unit | null = null
  // "x2", "× 2", "2x" at the end or the start.
  const times = s.match(new RegExp(String.raw`^(.*?)\s*[x×]\s*(${NUM})$`, 'i')) || s.match(new RegExp(String.raw`^(${NUM})\s*[x×]\s+(.*)$`, 'i'))
  if (times) {
    const [a, b] = /^\d/.test(times[1]!) ? [times[2]!, times[1]!] : [times[1]!, times[2]!]
    s = a
    quantity = num(b)
  } else {
    // "2 L lait", "3kg pommes", "6 yaourts" at the start; "lait 2 L" at the end.
    const lead = s.match(new RegExp(String.raw`^(${NUM})\s*(${UNIT_RE})?(?=\s|$)\.?\s*(.*)$`, 'i'))
    const trail = s.match(new RegExp(String.raw`^(.*\S)\s+(${NUM})\s*(${UNIT_RE})?$`, 'i'))
    const m = lead && lead[3] ? lead : null
    if (m) {
      quantity = num(m[1]!)
      unit = m[2] ? UNITS[m[2].toLowerCase()] ?? null : null
      s = m[3]!
    } else if (trail) {
      quantity = num(trail[2]!)
      unit = trail[3] ? UNITS[trail[3].toLowerCase()] ?? null : null
      s = trail[1]!
    }
  }
  s = tidy(s.replace(/^(?:de|d'|d’|of)\s*/i, ''))
  if (!s) return null
  if (quantity !== null && (!(quantity > 0) || quantity > 99999)) quantity = null
  if (quantity === 1 && !unit) quantity = null
  return { name: capitalise(s), quantity, unit }
}

// --- dates and times (Agenda and Tempo) -----------------------------------------------------------------------

interface Found { date: Date | null; rest: string; order?: boolean }

/** Relative words, weekdays, "8 janvier (2027)", "January 8", "8/1(/2027)", "le 1er". */
function findDate(text: string, now: Date, lang: string, futureOnly: boolean): Found {
  const t0 = today(now)
  const f = fold(text)
  const take = (m: RegExpMatchArray, date: Date | null, order = false): Found => ({
    date,
    rest: tidy(text.slice(0, m.index!) + ' ' + text.slice(m.index! + m[0].length)),
    order,
  })
  let m: RegExpMatchArray | null
  // after tomorrow before tomorrow: "après-demain" contains "demain".
  if ((m = f.match(/(?<![\p{L}])(?:apres[- ]demain|the day after tomorrow|day after tomorrow|بعد غد)(?![\p{L}])/u))) return take(m, addDays(t0, 2))
  if ((m = f.match(/(?<![\p{L}])(?:demain|tomorrow|غدا|غدًا|غداً|بكرة)(?![\p{L}])/u))) return take(m, addDays(t0, 1))
  if ((m = f.match(/(?<![\p{L}])(?:aujourd'hui|aujourd’hui|aujourdhui|today|tonight|ce soir|اليوم|الليلة)(?![\p{L}])/u))) return take(m, t0)
  // "in 3 weeks", "dans 3 semaines", "بعد 3 أسابيع"
  if ((m = f.match(/(?<![\p{L}])(?:in|dans|بعد)\s+(\d+)\s*(days?|jours?|weeks?|semaines?|months?|mois|أيام|يوم|أسابيع|أسبوع|أشهر|شهر)(?![\p{L}])/u))) {
    const n = Number(m[1])
    const u = m[2]!
    const d = /^(day|jour|أيام|يوم)/.test(u) ? addDays(t0, n) : /^(week|semaine|أسابيع|أسبوع)/.test(u) ? addDays(t0, 7 * n) : new Date(t0.getFullYear(), t0.getMonth() + n, t0.getDate())
    return take(m, d)
  }
  if ((m = f.match(/(?<![\p{L}])(?:fin du mois|end of (?:the )?month|نهاية الشهر)(?![\p{L}])/u))) return take(m, new Date(t0.getFullYear(), t0.getMonth() + 1, 0))
  // "8 janvier 2027", "1er février", "le 12 mars"
  const year = (y: string | undefined) => (y ? Number(y.length === 2 ? '20' + y : y) : null)
  const resolve = (d: number, mo: number, y: number | null) => {
    if (y) return day(y, mo, d)
    let v = day(t0.getFullYear(), mo, d)
    if (v && v < t0) v = day(t0.getFullYear() + 1, mo, d)
    return v
  }
  // A year directly followed by a currency is an amount ("2400 CHF"), never a year.
  const notAmount = String.raw`(?!\s*(?:chf|eur|usd|gbp|€|\$|£|fr\.?|francs?|euros?|dollars?))`
  if ((m = f.match(new RegExp(String.raw`(?<![\p{L}\d])(?:le\s+|the\s+)?(\d{1,2})(?:er|st|nd|rd|th)?\s+(?:de\s+)?(${MONTH_RE})\.?(?:\s+(\d{4})${notAmount})?(?![\p{L}])`, 'u')))) {
    const v = resolve(Number(m[1]), MONTHS[m[2]!]!, year(m[3]))
    if (v) return take(m, v)
  }
  if ((m = f.match(new RegExp(String.raw`(?<![\p{L}])(${MONTH_RE})\.?\s+(\d{1,2})(?:st|nd|rd|th)?(?:,?\s+(\d{4})${notAmount})?(?![\p{L}\d])`, 'u')))) {
    const v = resolve(Number(m[2]), MONTHS[m[1]!]!, year(m[3]))
    if (v) return take(m, v)
  }
  // Numeric: day/month in French and Arabic; in English month/day unless one side is above 12.
  if ((m = f.match(/(?<![\d/.])(\d{1,2})[/.](\d{1,2})(?:[/.](\d{2}|\d{4}))?(?![\d/.])/))) {
    const a = Number(m[1])
    const b = Number(m[2])
    let d = a
    let mo = b
    let order = false
    if (lang === 'en') {
      if (a <= 12 && b <= 12 && a !== b) {
        ;[d, mo] = [b, a]
        order = true
      } else if (a <= 12 && b > 12) [d, mo] = [b, a]
    }
    const v = mo >= 1 && mo <= 12 ? resolve(d, mo - 1, year(m[3])) : null
    if (v) return take(m, v, order)
  }
  // "le 1er", "le 15" (this month, or next month when it has passed)
  if ((m = f.match(/(?<![\p{L}])(?:le|the|on the)\s+(\d{1,2})(?:er|st|nd|rd|th)?(?![\p{L}\d:h])/u))) {
    const n = Number(m[1])
    let v = day(t0.getFullYear(), t0.getMonth(), n)
    if (!v || v < t0) {
      const next = new Date(t0.getFullYear(), t0.getMonth() + 1, 1)
      // The 31st in a 30-day month is its last day, as in the Tempo series.
      v = day(next.getFullYear(), next.getMonth(), n) ?? new Date(next.getFullYear(), next.getMonth() + 1, 0)
    }
    return take(m, v)
  }
  if ((m = f.match(new RegExp(String.raw`(?<![\p{L}])(?:(?:next|prochain|يوم)\s+)?(${WEEKDAY_RE})\.?(?:\s+(?:prochain|next|القادم))?(?![\p{L}])`, 'u')))) {
    const target = WEEKDAYS[m[1]!]!
    let diff = (target - t0.getDay() + 7) % 7
    if (diff === 0 && futureOnly) diff = 7
    return take(m, addDays(t0, diff))
  }
  return { date: null, rest: text }
}

/** "14h", "14 h 30", "14:30", "2pm", "2:30 pm", "à 9h15", "at 2pm", "الساعة 14:00". */
function findTime(text: string): { time: string | null; rest: string } {
  const f = fold(text)
  const patterns: RegExp[] = [
    /(?:(?<![\p{L}])(?:a|à|at|vers|around|الساعة)\s+)?(?<![\d:])(\d{1,2})(?::(\d{2}))?\s*(am|pm|a\.m\.|p\.m\.)(?![\p{L}])/u,
    /(?:(?<![\p{L}])(?:a|à|at|vers|around|الساعة)\s+)?(?<![\d:])(\d{1,2})\s*h\s*(\d{2})?(?![\p{L}\d])/u,
    /(?:(?<![\p{L}])(?:a|à|at|vers|around|الساعة)\s+)?(?<![\d:/])(\d{1,2}):(\d{2})(?![\d])/u,
    /(?<![\p{L}])(?:a|à|at|الساعة)\s+(\d{1,2})(?![\p{L}\d:/.])/u,
  ]
  for (const re of patterns) {
    const m = f.match(re)
    if (!m) continue
    let h = Number(m[1])
    const min = m[2] ? Number(m[2]) : 0
    const mer = m[3]?.replace(/\./g, '')
    if (mer === 'pm' && h < 12) h += 12
    if (mer === 'am' && h === 12) h = 0
    if (h > 23 || min > 59) continue
    return { time: `${pad(h)}:${pad(min)}`, rest: tidy(text.slice(0, m.index!) + ' ' + text.slice(m.index! + m[0].length)) }
  }
  return { time: null, rest: text }
}

// --- Agenda ---------------------------------------------------------------------------------------------------

const ME = /^(?:moi|me|myself|moi-meme|لي|انا|أنا)$/u

/** "Médecin — lundi à 14 h — Genève — pour moi" → Médecin · lun. 21 déc. · 14:00 · Genève · you. */
export function parseAgenda(input: string, opts: { now: Date; lang: string; people: Person[] }): AgendaDraft {
  let text = westernDigits(input.normalize('NFC'))
  const people: string[] = []
  // People after "pour/avec/for/with/مع/لـ": known first names of the server's accounts, or "me".
  text = text.replace(/(?:^|\s)(?:pour|avec|for|with|مع|ل|لـ)\s+([\p{L}'’-]+(?:\s+(?:et|and|و)\s+[\p{L}'’-]+)*)/giu, (whole, names: string) => {
    const found = names.split(/\s+(?:et|and|و)\s+/i).map((n) => {
      const k = fold(n)
      if (ME.test(k)) return 'me'
      return opts.people.find((p) => fold(p.name.split(/\s+/)[0] || '') === k)?.id ?? null
    })
    if (found.every(Boolean)) {
      people.push(...(found as string[]))
      return ' '
    }
    return whole
  })
  const segments = text.split(/\s+[—–-]\s+|\s*[—–]\s*/).map(tidy).filter(Boolean)
  let date: Date | null = null
  let order = false
  let time: string | null = null
  let location: string | null = null
  const titleParts: string[] = []
  segments.forEach((seg, i) => {
    let s = seg
    if (!date) {
      const d = findDate(s, opts.now, opts.lang, false)
      if (d.date) {
        date = d.date
        order = !!d.order
        s = d.rest
      }
    }
    if (!time) {
      const t = findTime(s)
      if (t.time) {
        time = t.time
        s = t.rest
      }
    }
    s = tidy(s.replace(/(?:^|\s)(?:le|the|on)$/i, ''))
    if (!s) return
    // A later segment that is only a name is the place ("— Genève —").
    if (i > 0 && !location && segments.length > 1) {
      location = s.replace(/^(?:à|a|at|in|au|chez|في)\s+/i, '')
      return
    }
    // "… à Genève" / "at the Cinema": a capitalised word after a place preposition.
    const at = s.match(/^(.*?)\s+(?:à|at|in|au|chez|في)\s+(\p{Lu}[\p{L}'’ -]*)$/u)
    if (at && !location) {
      location = tidy(at[2]!)
      s = at[1]!
    }
    titleParts.push(s)
  })
  const ambiguous: AgendaDraft['ambiguous'] = []
  if (!date) ambiguous.push('date')
  if (order) ambiguous.push('order')
  const d = date as Date | null
  return {
    title: capitalise(tidy(titleParts.join(' '))),
    date: d ? iso(d) : null,
    time,
    location,
    people: [...new Set(people)],
    ambiguous,
  }
}

// --- Tempo ----------------------------------------------------------------------------------------------------

const CURRENCIES: Record<string, string> = { chf: 'CHF', fr: 'CHF', 'fr.': 'CHF', franc: 'CHF', francs: 'CHF', eur: 'EUR', '€': 'EUR', euro: 'EUR', euros: 'EUR', usd: 'USD', $: 'USD', dollar: 'USD', dollars: 'USD', gbp: 'GBP', '£': 'GBP' }
const CUR_RE = String.raw`chf|eur|usd|gbp|€|\$|£|fr\.?|francs?|euros?|dollars?`

/** "Impôts le 31 mars 2400 CHF" → 31 March · 2 400 CHF; "Loyer le 1er chaque mois". */
export function parseTempo(input: string, opts: { now: Date; lang: string }): TempoDraft {
  let text = westernDigits(input.normalize('NFC'))
  let amount: number | null = null
  let currency: string | null = null
  let repeat: TempoDraft['repeat'] = null
  let remindDays: number[] | null = null
  const cut = (m: RegExpMatchArray) => {
    text = tidy(text.slice(0, m.index!) + ' ' + text.slice(m.index! + m[0].length))
  }
  let f = fold(text)
  // Amount: "1850 CHF", "CHF 15", "40 €", "12.95 CHF", "1'850 CHF".
  let m = f.match(new RegExp(String.raw`(?<![\p{L}\d])(\d{1,3}(?:['’ ]\d{3})+|\d+)(?:[.,](\d{1,2}))?\s*(${CUR_RE})(?![\p{L}])`, 'u'))
    || f.match(new RegExp(String.raw`(?<![\p{L}])(${CUR_RE})\s*(\d{1,3}(?:['’ ]\d{3})+|\d+)(?:[.,](\d{1,2}))?(?![\d])`, 'u'))
  if (m) {
    const lead = /^\d/.test(m[1]!)
    const whole = (lead ? m[1]! : m[2]!).replace(/['’ ]/g, '')
    const cents = lead ? m[2] : m[3]
    amount = Number(whole + (cents ? '.' + cents : ''))
    currency = CURRENCIES[(lead ? m[3]! : m[1]!).toLowerCase()] ?? null
    cut(m)
  }
  f = fold(text)
  // Reminder: "3 jours avant", "une semaine avant", "3 days before", "la veille", "the day before".
  if ((m = f.match(/(?<![\p{L}])(?:(\d+|un|une|one|a)\s+(jours?|days?|semaines?|weeks?|mois|months?)\s+(?:avant|before|earlier|à l'avance|in advance)|(la veille|the day before|the eve))(?![\p{L}])/u))) {
    if (m[3]) remindDays = [1]
    else {
      const n = /^\d+$/.test(m[1]!) ? Number(m[1]) : 1
      const u = m[2]!
      const days = /^(semaine|week)/.test(u) ? 7 * n : /^(mois|month)/.test(u) ? 30 : n
      remindDays = [[0, 1, 3, 7, 14, 30].reduce((best, d) => (Math.abs(d - days) < Math.abs(best - days) ? d : best), 0)]
    }
    cut(m)
  }
  f = fold(text)
  // Repetition.
  const unitFreq = (u: string): Freq | null =>
    /^(jour|day|يوم|daily|quotidien)/.test(u) ? 'daily' : /^(semaine|week|أسبوع|weekly|hebdo)/.test(u) ? 'weekly'
      : /^(mois|month|شهر|monthly|mensuel)/.test(u) ? 'monthly' : /^(an|annee|year|سنة|عام|yearly|annuel)/.test(u) ? 'yearly' : null
  if ((m = f.match(/(?<![\p{L}])(?:chaque|tous les|toutes les|every|each|كل)\s+(?:(\d+)\s+)?(jours?|semaines?|mois|ans|annees?|annee|an|days?|weeks?|months?|years?|يوم|أسبوع|شهر|سنة|عام|أيام|أسابيع|أشهر|سنوات)(?![\p{L}])/u))) {
    const freq = unitFreq(m[2]!)
    if (freq) {
      repeat = { freq, interval: m[1] ? Math.max(1, Math.min(99, Number(m[1]))) : 1 }
      cut(m)
    }
  } else if ((m = f.match(/(?<![\p{L}])(daily|weekly|monthly|yearly|annually|quotidien(?:ne)?|hebdomadaire|mensuel(?:le)?|annuel(?:le)?|يوميا|يوميًا|أسبوعيا|أسبوعيًا|شهريا|شهريًا|سنويا|سنويًا)(?![\p{L}])/u))) {
    const w = m[1]!
    const freq: Freq = /^(daily|quotid|يومي)/.test(w) ? 'daily' : /^(weekly|hebdo|أسبوعي)/.test(w) ? 'weekly' : /^(monthly|mensuel|شهري)/.test(w) ? 'monthly' : 'yearly'
    repeat = { freq, interval: 1 }
    cut(m)
  }
  const d = findDate(text, opts.now, opts.lang, true)
  text = d.rest
  return {
    title: capitalise(tidy(text.replace(/(?:^|\s)(?:le|the|on|du|pour|for|avant|before|by)$/i, ''))),
    due: d.date ? iso(d.date) : null,
    repeat,
    amount,
    currency,
    remindDays,
  }
}
