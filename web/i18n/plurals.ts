// CLDR plural rules for vue-i18n, which picks a message's form by index ("a | b | c"). English keeps vue-i18n's
// default (one | other, or zero | one | other).
//
// Arabic messages have the six CLDR forms in CLDR order: zero | one | two | few | many | other
// (few: 3–10, many: 11–99, in the last two digits). French messages have one | other, where 0 and 1 are "one",
// or zero | one | other.

export function arabicPlural(choice: number, choicesLength: number): number {
  const n = Math.abs(choice)
  if (choicesLength !== 6) return n === 0 ? 0 : n === 1 ? Math.min(1, choicesLength - 1) : choicesLength - 1
  if (n === 0) return 0
  if (n === 1) return 1
  if (n === 2) return 2
  const r = n % 100
  if (r >= 3 && r <= 10) return 3
  if (r >= 11 && r <= 99) return 4
  return 5
}

export function frenchPlural(choice: number, choicesLength: number): number {
  const n = Math.abs(choice)
  if (choicesLength === 2) return n < 2 ? 0 : 1
  return n === 0 ? 0 : n < 2 ? 1 : 2
}

// Numbers and dates in Arabic use Western digits, as the counts inside messages do (one numbering choice).
export function intlLocale(locale: string): string {
  return locale === 'ar' ? 'ar-u-nu-latn' : locale
}
