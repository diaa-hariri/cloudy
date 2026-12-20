import { intlLocale } from '~~/i18n/plurals'

// Calendar days, instants in a zone, times and amounts for Basket, Agenda and Tempo, in the interface language.
// Days are "2026-12-21" values (no time zone); instants are ISO strings with their offset.
export function useMoments() {
  const { locale, t } = useI18n()
  const loc = () => intlLocale(locale.value)
  const parseDay = (d: string) => {
    const [y, m, dd] = d.split('-').map(Number)
    return new Date(y!, m! - 1, dd!)
  }
  const fmt = (opts: Intl.DateTimeFormatOptions, zone?: string) => {
    try {
      return new Intl.DateTimeFormat(loc(), zone ? { ...opts, timeZone: zone } : opts)
    } catch {
      return new Intl.DateTimeFormat(loc(), opts) // an unknown zone: the device's
    }
  }
  // French writes times "13h30" (Switzerland and France); other languages keep their own form. Inputs are unchanged.
  const hours = (f: Intl.DateTimeFormat, v: Date) => {
    if (!locale.value.startsWith('fr')) return f.format(v)
    const parts = f.formatToParts(v)
    return parts
      .map((p, i) => (p.type === 'literal' && parts[i - 1]?.type === 'hour' && parts[i + 1]?.type === 'minute' ? 'h' : p.value))
      .join('')
  }
  return {
    parseDay,
    /** "Mon 21 Dec" (with the year when it is not this year). */
    day(d: string, long = false) {
      const v = parseDay(d)
      const year = v.getFullYear() !== new Date().getFullYear()
      return fmt({ weekday: long ? 'long' : 'short', day: 'numeric', month: long ? 'long' : 'short', ...(year ? { year: 'numeric' } : {}) }).format(v)
    },
    /** "Mon 21 Dec, 14:00" of an instant, in the appointment's zone. */
    instant(iso: string, zone?: string) {
      return hours(fmt({ weekday: 'short', day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' }, zone || undefined), new Date(iso))
    },
    /** "14:00" from a wall-clock "2026-12-21T14:00". */
    time(local: string) {
      const [h, m] = local.slice(11, 16).split(':').map(Number)
      return hours(fmt({ hour: '2-digit', minute: '2-digit' }), new Date(2000, 0, 1, h, m))
    },
    money(amount: number, currency: string) {
      try {
        return new Intl.NumberFormat(loc(), currency ? { style: 'currency', currency, maximumFractionDigits: amount % 1 ? 2 : 0 } : {}).format(amount)
      } catch {
        return `${amount} ${currency}`.trim()
      }
    },
    /** "today", "tomorrow", "in 3 days", "2 days ago" between calendar days. */
    daysFrom(n: number) {
      return new Intl.RelativeTimeFormat(loc(), { numeric: 'auto' }).format(n, 'day')
    },
    month(y: number, m: number) {
      return fmt({ month: 'long', year: 'numeric' }).format(new Date(y, m, 1))
    },
    weekdayShort(d: Date) {
      return fmt({ weekday: 'short' }).format(d)
    },
    t,
  }
}

export const isoDay = (d: Date) => `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`
export const deviceZone = () => Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC'
export const newId = () => crypto.randomUUID()
