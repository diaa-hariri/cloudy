import type { CloudyNotification } from '~/utils/types'

// Notification centre state shared by the bell and the settings page. Delivery: Frappe's socket.io pushes
// `cloudy_notification` with the unread count to the user's room; while the socket is down (or before it
// connects) the unread count is polled every POLL_MS and when the tab becomes visible again.
const POLL_MS = 60_000

export function useNotifications() {
  const api = useApi()
  const unread = useState('notif-unread', () => 0)
  const items = useState<CloudyNotification[] | null>('notif-items', () => null)
  const next = useState<string | null>('notif-next', () => null)
  const live = useState('notif-live', () => false)

  async function refreshCount() {
    const r = await api.get<{ unread: number }>('/notifications/summary').catch(() => null)
    if (r && r.unread !== unread.value) {
      unread.value = r.unread
      if (items.value) await load()
    }
  }

  async function load(more = false) {
    const q = new URLSearchParams({ limit: '30' })
    if (more && next.value) q.set('before', next.value)
    const r = await api.get<{ items: CloudyNotification[]; unread: number; next: string | null }>('/notifications?' + q)
    items.value = more && items.value ? [...items.value, ...r.items] : r.items
    unread.value = r.unread
    next.value = r.next
  }

  function patch(view: CloudyNotification) {
    if (items.value) items.value = items.value.map((n) => (n.id === view.id ? view : n))
  }

  async function setRead(n: CloudyNotification, read = true) {
    if (n.read === read) return
    const view = await api.post<CloudyNotification>(`/notifications/${n.id}/${read ? 'read' : 'unread'}`)
    patch(view)
    unread.value = Math.max(0, unread.value + (read ? -1 : 1))
  }

  async function readAll() {
    const r = await api.post<{ unread: number }>('/notifications/read-all', {})
    unread.value = r.unread
    if (items.value) items.value = items.value.map((n) => ({ ...n, read: true }))
  }

  async function remove(n: CloudyNotification) {
    await api.del(`/notifications/${n.id}`)
    if (items.value) items.value = items.value.filter((x) => x.id !== n.id)
    if (!n.read) unread.value = Math.max(0, unread.value - 1)
  }

  return { unread, items, next, live, load, refreshCount, setRead, readAll, remove }
}

// One realtime connection per tab, started by the bell. socket.io-client is loaded only when needed.
let started = false
export function startRealtime() {
  if (started || import.meta.server) return
  started = true
  const { session, load: loadSession } = useSession()
  const n = useNotifications()
  let timer: ReturnType<typeof setInterval> | undefined
  const poll = () => {
    if (!n.live.value && document.visibilityState === 'visible') n.refreshCount()
  }
  timer = setInterval(poll, POLL_MS)
  document.addEventListener('visibilitychange', () => document.visibilityState === 'visible' && n.refreshCount())
  n.refreshCount()

  const rt = session.value?.realtime
  if (!rt) return
  import('socket.io-client')
    .then(({ io }) => {
      const socket = io(rt.namespace, { path: rt.path, withCredentials: true, transports: ['websocket'], reconnectionDelayMax: 30_000 })
      socket.on('connect', () => {
        n.live.value = true
        n.refreshCount()
      })
      socket.on('disconnect', () => (n.live.value = false))
      // The server refused the connection (busy or restarting): the library does not try again by itself.
      let refused = 0
      let ended = false
      socket.on('connect', () => (refused = 0))
      socket.on('connect_error', () => {
        if (!socket.active) setTimeout(() => started && !ended && socket.connect(), Math.min(1000 * 2 ** refused++, 30_000))
      })
      // An administrator turned an app on or off (D-189): the session's apps follow without a reload.
      socket.on('cloudy_apps_changed', () => {
        loadSession().catch(() => {})
      })
      for (const event of ['basket_changed', 'agenda_changed', 'tempo_changed', 'flow_changed']) socket.on(event, (data: unknown) => emitAppEvent(event, data))
      socket.on('cloudy_notification', async (data: { unread?: number }) => {
        if (typeof data?.unread === 'number' && data.unread !== n.unread.value) {
          n.unread.value = data.unread
          if (n.items.value) await n.load()
        }
      })
      // Signed out: close the socket and stop polling.
      watch(() => session.value, (s) => {
        if (!s) {
          ended = true
          socket.close()
          if (timer) clearInterval(timer)
          timer = undefined
          started = false
        }
      })
    })
    .catch(() => {
      // Polling keeps working without the socket.
    })
}
