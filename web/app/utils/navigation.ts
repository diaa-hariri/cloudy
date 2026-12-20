import { intlLocale } from '~~/i18n/plurals'
// Only same-origin paths are accepted as a return target (no open redirects). The target is parsed as a URL
// rather than matched against a list of characters: a native app's authorization request carries
// `redirect_uri=cloudy://oauth/callback` in its query, legal there, and must survive sign-in (N-017).
const NEXT_BASE = 'https://next.invalid'
export function safeNext(value: unknown): string | null {
  if (typeof value !== 'string' || value.length > 2048 || !value.startsWith('/') || value.startsWith('//')) return null
  if (/[\\\u0000-\u001f\u007f]/.test(value)) return null // backslashes and controls: browsers read "/\x" as "//x"
  try {
    const url = new URL(value, NEXT_BASE)
    if (url.origin !== NEXT_BASE) return null
    // The normalized result is checked too: "/..//host" normalizes to the protocol-relative "//host".
    const result = url.pathname + url.search + url.hash
    return result.startsWith('/') && !result.startsWith('//') && !result.startsWith('/\\') ? result : null
  } catch {
    return null
  }
}

// Single-use link tokens travel in the URL fragment (#token=…), so they never reach server logs.
export function fragmentToken(): string | null {
  const match = /(?:^|[#&])token=([A-Za-z0-9_-]{43})(?:&|$)/.exec(window.location.hash)
  return match ? match[1]! : null
}

export function formatBytes(bytes: number, locale: string): string {
  // Intl's sanctioned byte units give localized names ("7 B", "7 o", "7 بايت") and correct ordering in RTL.
  const units = ['byte', 'kilobyte', 'megabyte', 'gigabyte', 'terabyte', 'petabyte']
  let value = bytes
  let unit = 0
  while (value >= 1000 && unit < units.length - 1) {
    value /= 1000
    unit++
  }
  if (unit === 0 && locale.startsWith('en')) return `${Math.round(value)} B` // Intl says "7 byte"
  // French separates the unit with a narrow no-break space; the design sets sizes with a full one ("6,6 Go").
  return new Intl.NumberFormat(intlLocale(locale), { style: 'unit', unit: units[unit], unitDisplay: 'short', maximumFractionDigits: unit ? 1 : 0 })
    .format(value)
    .replace(/\u202f/g, '\u00a0')
}
