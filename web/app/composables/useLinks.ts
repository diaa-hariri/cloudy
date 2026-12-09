import type { ShareLink, ShareTarget } from '~/utils/types'
import type { ArchiveLink } from '~/utils/download'

// Share links: the owner's side (list, create, change, revoke) and the visitor's side (no account).
export function useLinks() {
  const api = useApi()
  const grantKey = (token: string) => `cloudy-link-grant:${token}`
  const grant = (token: string) => (import.meta.client ? sessionStorage.getItem(grantKey(token)) : null)
  const headers = (token: string): Record<string, string> => {
    const g = grant(token)
    return g ? { 'X-Cloudy-Link-Grant': g } : {}
  }
  return {
    list: (target?: { type: ShareTarget; id: string }) =>
      api.get<{ links: ShareLink[] }>(target ? `/links?target_type=${target.type}&target_id=${target.id}` : '/links'),
    create: (body: { target_type: ShareTarget; target_id: string; expires_at?: string | null; password?: string; allow_download?: boolean }) =>
      api.post<ShareLink>('/links', body),
    update: (id: string, body: { expires_at?: string | null; password?: string; clear_password?: boolean; allow_download?: boolean }) =>
      api.patch<ShareLink>(`/links/${id}`, body),
    revoke: (id: string) => api.post(`/links/${id}/revoke`),
    absolute: (url: string) => (import.meta.client ? window.location.origin : '') + url,
    // visitor
    open: (token: string) => api.get<Record<string, unknown>>(`/public/links/${token}`, { headers: headers(token) }),
    unlock: async (token: string, password: string) => {
      const answer = await api.post<{ grant: string | null }>(`/public/links/${token}/unlock`, { password })
      if (answer.grant) sessionStorage.setItem(grantKey(token), answer.grant)
    },
    content: <T>(token: string, query: Record<string, string> = {}) =>
      api.get<T>(`/public/links/${token}/content${Object.keys(query).length ? '?' + new URLSearchParams(query) : ''}`, { headers: headers(token) }),
    archive: (token: string, folder?: string) =>
      api.post<ArchiveLink>(`/public/links/${token}/archive`, folder ? { folder } : {}, { headers: headers(token) }),
    download: (token: string, itemId?: string, attachment = true) =>
      api.post<{ url: string }>(`/public/links/${token}/download`, { ...(itemId ? { item_id: itemId } : {}), attachment }, { headers: headers(token) }),
  }
}
