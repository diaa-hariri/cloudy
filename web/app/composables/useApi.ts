import { ApiProblem } from '~/utils/problem'
import type { Session } from '~/utils/types'

const BASE = '/api/cloudy/v1'

// Requests still running when the page is left are cancelled by the app itself, not torn down by the
// browser: Safari reports torn-down same-origin requests as access-control failures, and it tears them
// down before `pagehide` when another address is opened. So they are cancelled at `beforeunload` too,
// unless a guard (a running upload) is about to make the browser ask whether to leave. If the page is
// still there a moment later (the user stayed), and when it returns from the back-forward cache, a fresh
// controller is used.
let leaving = new AbortController()
const unloadGuards = new Set<() => boolean>()
function leave() {
  if (leaving.signal.aborted) return
  leaving.abort()
  setTimeout(() => {
    if (leaving.signal.aborted) leaving = new AbortController()
  }, 1500)
}
if (import.meta.client) {
  window.addEventListener('beforeunload', () => {
    if (![...unloadGuards].some((guard) => guard())) leave()
  })
  window.addEventListener('pagehide', () => leaving.abort())
  window.addEventListener('pageshow', (e) => {
    if (e.persisted) leaving = new AbortController()
  })
}
// A component that asks before the page is left while `active()` holds (its own beforeunload listener).
export function useUnloadGuard(active: () => boolean) {
  onMounted(() => unloadGuards.add(active))
  onBeforeUnmount(() => unloadGuards.delete(active))
}

type Method = 'GET' | 'POST' | 'PUT' | 'PATCH' | 'DELETE'

// Thin client for the Cloudy API: same-origin cookies, the CSRF header on every state change,
// problem+json turned into ApiProblem. A 401 on a signed-in call clears the session, and the route
// middleware sends the user to sign-in.
export function useApi() {
  const csrf = useState<string | null>('csrf', () => null)
  const session = useState<Session | null | undefined>('session')
  const i18n = useNuxtApp().$i18n

  async function request<T>(method: Method, path: string, body?: unknown, extra: Record<string, string> = {}, signal?: AbortSignal): Promise<T> {
    // The interface language, not the browser's: the server names places in it.
    const headers: Record<string, string> = { Accept: 'application/json', 'Accept-Language': i18n.locale.value, ...extra }
    if (body !== undefined) headers['Content-Type'] = 'application/json'
    if (method !== 'GET' && csrf.value) headers['X-Frappe-CSRF-Token'] = csrf.value
    let response: Response
    try {
      response = await fetch(BASE + path, {
        method,
        headers,
        credentials: 'same-origin',
        cache: 'no-store',
        body: body === undefined ? undefined : JSON.stringify(body),
        signal: signal ? AbortSignal.any([signal, leaving.signal]) : leaving.signal,
      })
    } catch (e) {
      if (signal?.aborted || leaving.signal.aborted) throw e // cancelled: by the caller (a newer request replaced it) or because the page is being left
      throw new ApiProblem(0, 'network_error', 'Network error')
    }
    if (response.status === 204) return undefined as T
    const type = response.headers.get('Content-Type') || ''
    const cancelled = () => signal?.aborted || leaving.signal.aborted
    // A cancel can also cut the body after the headers: that stays a cancel, never an empty answer.
    const data = type.includes('json')
      ? await response.json().catch((e) => {
          if (cancelled()) throw e
          return null
        })
      : null
    if (!response.ok) {
      const p = (data || {}) as Record<string, unknown>
      const problem = new ApiProblem(
        response.status,
        String(p.code || (response.status >= 500 ? 'service_unavailable' : 'error')),
        String(p.title || response.statusText),
        p,
      )
      // A share link's "password required" is not about the visitor's own session.
      if (response.status === 401 && session.value && !path.startsWith('/auth/') && !path.startsWith('/public/')) session.value = null
      throw problem
    }
    if (data && typeof data === 'object' && 'csrf_token' in data) csrf.value = (data as { csrf_token: string }).csrf_token
    return data as T
  }

  return {
    get: <T>(path: string, opts: { headers?: Record<string, string>; signal?: AbortSignal } = {}) => request<T>('GET', path, undefined, opts.headers, opts.signal),
    post: <T>(path: string, body: unknown = {}, opts: { headers?: Record<string, string> } = {}) => request<T>('POST', path, body, opts.headers),
    put: <T>(path: string, body?: unknown) => request<T>('PUT', path, body),
    patch: <T>(path: string, body: unknown) => request<T>('PATCH', path, body),
    del: <T>(path: string) => request<T>('DELETE', path),
  }
}
