import { intlLocale } from '~~/i18n/plurals'
import { formatBytes } from '~/utils/navigation'

// Locale-aware formatting for sizes, dates and relative times.
export function useFormat() {
  const { locale, t } = useI18n()
  const bytes = (n: number | null | undefined) => formatBytes(Number(n || 0), locale.value)
  const date = (v: string | null | undefined, withTime = true) =>
    v
      ? new Intl.DateTimeFormat(intlLocale(locale.value), withTime ? { dateStyle: 'medium', timeStyle: 'short' } : { dateStyle: 'medium' }).format(
          new Date(v.replace(' ', 'T')),
        )
      : '—'
  const relative = (v: string | null | undefined) => {
    if (!v) return '—'
    const seconds = (new Date(v.replace(' ', 'T')).getTime() - Date.now()) / 1000
    const rtf = new Intl.RelativeTimeFormat(intlLocale(locale.value), { numeric: 'auto' })
    const steps: [number, Intl.RelativeTimeFormatUnit][] = [
      [60, 'second'], [3600, 'minute'], [86400, 'hour'], [604800, 'day'], [2629800, 'week'], [31557600, 'month'], [Infinity, 'year'],
    ]
    let prev = 1
    for (const [limit, unit] of steps) {
      if (Math.abs(seconds) < limit) return rtf.format(Math.round(seconds / prev), unit)
      prev = limit
    }
    return date(v)
  }
  const number = (n: number) => new Intl.NumberFormat(intlLocale(locale.value)).format(n)
  // "Alex, Sam and Léa" in the interface language.
  const list = (items: string[]) => new Intl.ListFormat(intlLocale(locale.value), { type: 'conjunction' }).format(items)
  // Lists (design): "Aujourd’hui, 08:40", "Hier, 14:30", "20 nov.", "20 nov. 2025".
  // Table dates (design 42): "Aujourd’hui, 08:40", "Hier, 14:30", "20 nov."; `brief` is the card form
  // (design 40): "08:40", "hier 20:10", "20 nov.".
  const short = (v: string | null | undefined, brief = false) => {
    if (!v) return '—'
    const d = new Date(v.replace(' ', 'T'))
    const day = (x: Date) => new Date(x.getFullYear(), x.getMonth(), x.getDate()).getTime()
    const diff = Math.round((day(new Date()) - day(d)) / 86400000)
    const time = new Intl.DateTimeFormat(intlLocale(locale.value), { hour: '2-digit', minute: '2-digit' }).format(d)
    if (diff === 0) return brief ? time : t('common.todayAt', { time })
    if (diff === 1) return t(brief ? 'common.yesterdayBrief' : 'common.yesterdayAt', { time })
    const sameYear = d.getFullYear() === new Date().getFullYear()
    return new Intl.DateTimeFormat(intlLocale(locale.value), sameYear ? { day: 'numeric', month: 'short' } : { day: 'numeric', month: 'short', year: 'numeric' }).format(d)
  }
  const brief = (v: string | null | undefined) => short(v, true)
  // "08:40" for a moment of this session (the app's language, Western digits in Arabic).
  const clock = (d: Date) => new Intl.DateTimeFormat(intlLocale(locale.value), { hour: '2-digit', minute: '2-digit' }).format(d)
  // "mars 2025" (design 36: partners "depuis mars 2025").
  const monthYear = (v: string | null | undefined) =>
    v ? new Intl.DateTimeFormat(intlLocale(locale.value), { month: 'long', year: 'numeric' }).format(new Date(v.replace(' ', 'T'))) : '—'
  return { bytes, date, relative, number, list, short, brief, monthYear, clock }
}
