import type { Space, Usage } from '~/utils/types'

// Shared shell state: the current space, the mobile drawer and the storage usage shown in the sidebar.
export function useSpace() {
  const route = useRoute()
  return computed<Space>(() => {
    const p = route.path
    if (p === '/lens' || p.startsWith('/lens/')) return 'lens'
    if (p === '/drive' || p.startsWith('/drive/')) return 'drive'
    if (p === '/admin' || p.startsWith('/admin/')) return 'admin'
    for (const id of ['basket', 'agenda', 'tempo', 'flow'] as const) if (p === '/' + id || p.startsWith(`/${id}/`)) return id
    return 'home'
  })
}

export function useStorageUsage() {
  const usage = useState<Usage | null>('shell-usage', () => null)
  const loading = useState<boolean>('shell-usage-loading', () => false)
  const fetchedAt = useState<number>('shell-usage-at', () => 0)
  const api = useApi()
  // force: after this tab changed storage (uploads, deletions); otherwise at most once a minute.
  async function refresh(force = true) {
    if (loading.value) return
    if (!force && Date.now() - fetchedAt.value < 60_000) return
    loading.value = true
    fetchedAt.value = Date.now()
    try {
      usage.value = await api.get<Usage>('/storage/usage')
    } catch {
      // The sidebar card simply stays hidden; pages report storage problems themselves.
    } finally {
      loading.value = false
    }
  }
  // Deletions made in another tab or device show when the user comes back to this one.
  if (import.meta.client && !useState('shell-usage-focus', () => false).value) {
    useState('shell-usage-focus').value = true
    document.addEventListener('visibilitychange', () => {
      if (document.visibilityState === 'visible' && usage.value) refresh(false)
    })
  }
  return { usage, refresh }
}

// Global keyboard shortcuts of the shell (see ShellHelp): ⌘/Ctrl J opens the command palette, "?" the help.
export function useShellDialogs() {
  const palette = useState('shell-palette', () => false)
  const help = useState('shell-help', () => false)
  const notifications = useState('shell-notifications', () => false)
  return { palette, help, notifications }
}
