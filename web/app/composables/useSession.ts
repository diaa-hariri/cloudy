import type { Account, Session, StartApp } from '~/utils/types'

type LoginAnswer = { status: 'signed_in' } | { status: 'two_factor_required'; challenge: string }

// Session state: undefined = not loaded yet, null = signed out.
export function useSession() {
  const session = useState<Session | null | undefined>('session', () => undefined)
  const api = useApi()

  async function load(): Promise<Session | null> {
    const data = await api.get<Session | { authenticated: false }>('/session')
    session.value = data.authenticated ? data : null
    return session.value
  }

  async function signIn(email: string, password: string): Promise<LoginAnswer> {
    const data = await api.post<Session & { status: string; challenge?: string }>('/auth/login', {
      email,
      password,
      device: describeDevice(),
    })
    if (data.challenge) return { status: 'two_factor_required', challenge: data.challenge }
    await load()
    return { status: 'signed_in' }
  }

  async function verify(challenge: string, code: string) {
    await api.post('/auth/login/two-factor', { challenge, code })
    await load()
  }

  async function signOut() {
    try {
      await api.post('/auth/logout')
    } finally {
      for (const forget of onSignOut) forget()
      session.value = null
    }
  }

  return { session, load, signIn, verify, signOut }
}

export function startPath(app: StartApp | undefined, session: Session): string {
  if (app === 'lens' && session.apps.lens) return '/lens'
  if (app === 'drive' && session.apps.drive) return '/drive'
  return '/'
}

// Applies the account's theme and language preferences to this browser.
export function useAccountPreferences() {
  const colorMode = useColorMode()
  const { setLocale, locales } = useI18n()

  async function apply(prefs: Account['preferences']) {
    colorMode.preference = prefs.theme
    const code = prefs.language?.slice(0, 2)
    if (code && locales.value.some((l) => l.code === code)) await setLocale(code as 'en' | 'fr' | 'ar')
  }

  return { apply }
}

// A readable device name for the device list ("Firefox on macOS"); never used for decisions.
function describeDevice() {
  const ua = navigator.userAgent
  const browser = /Edg\//.test(ua)
    ? 'Edge'
    : /Firefox\//.test(ua)
      ? 'Firefox'
      : /Chrome\//.test(ua)
        ? 'Chrome'
        : /Safari\//.test(ua)
          ? 'Safari'
          : 'Browser'
  const platform = /iPhone|iPad/.test(ua)
    ? 'iOS'
    : /Mac OS X/.test(ua)
      ? 'macOS'
      : /Android/.test(ua)
        ? 'Android'
        : /Windows/.test(ua)
          ? 'Windows'
          : /Linux/.test(ua)
            ? 'Linux'
            : ''
  return { kind: 'browser', name: platform ? `${browser} on ${platform}` : browser, platform }
}
