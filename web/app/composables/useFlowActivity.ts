import { useEventListener, useIntervalFn } from '@vueuse/core'
import { isProblem } from '~/utils/problem'
import type { FlowEntry } from '~/utils/types'

// A task's activity (D-208), read when its editor is open. What is being sent is kept apart from what the server has:
// a message shows at once, with its files, and leaves when the task itself and its files are there. Without a
// connection it waits in this tab and is sent again; its id was chosen here, so it can never appear twice.
// The messages, and apart from them what happened to the task: a long conversation never pushes that out of reach.
interface Part { entries: FlowEntry[]; more: boolean }
interface Page extends Part { events: Part; at: number }
const pages = shallowRef(new Map<string, Page>())
const busy = new Set<string>()
/** What is being written, per task. */
interface Draft { text: string; files: { file: File; url: string | null }[] }
const drafts = shallowRef(new Map<string, Draft>())

/** The task whose conversation is on the screen: a refusal is said there. */
const showing = ref<string | null>(null)

onFlowForget.add(() => {
  pages.value = new Map()
  for (const d of drafts.value.values()) for (const f of d.files) if (f.url) URL.revokeObjectURL(f.url)
  drafts.value = new Map()
  for (const m of flowOutgoing.value) for (const f of m.files) if (f.url) URL.revokeObjectURL(f.url)
  flowOutgoing.value = []
  busy.clear()
})

export function useFlowActivity() {
  const api = useApi()
  const flow = useFlow()
  const uploads = useUploads()
  const errorText = useErrorText()
  const toast = useToast()
  const { t } = useI18n()
  const { session } = useSession()
  const me = session.value?.user.id ?? ''
  // Written by this person, and they are still the one signed in.
  const mine = (m: { author: string }) => m.author === me && session.value?.user.id === me

  const put = (task: string, page: Page) => { pages.value = new Map(pages.value).set(task, page) }

  const part = (task: string, kind: 'message' | 'event', before?: number) => api.get<Part>(`/flow/tasks/${task}/activity?kind=${kind}${before ? `&before=${before}` : ''}`)
  function after(known: Part | undefined, res: Part): Part {
    const first = res.entries[0]?.seq ?? 0
    const older = res.more && known ? known.entries.filter((e) => e.seq < first) : []
    return { entries: [...older, ...res.entries], more: older.length ? known!.more : res.more }
  }
  /** The latest entries; what was read before them stays. */
  async function load(task: string) {
    const at = flow.taskMap.value.get(task)?.activity ?? 0
    const [messages, events] = await Promise.all([part(task, 'message'), part(task, 'event')])
    const known = pages.value.get(task)
    put(task, { ...after(known, messages), events: after(known?.events, events), at })
  }
  async function earlier(task: string, kind: 'message' | 'event' = 'message') {
    const of = (p?: Page): Part | undefined => (kind === 'event' ? p?.events : p)
    const first = of(pages.value.get(task))?.entries[0]
    if (!first) return
    const res = await part(task, kind, first.seq)
    const now = pages.value.get(task)!
    const more = { entries: [...res.entries, ...of(now)!.entries], more: res.more }
    put(task, kind === 'event' ? { ...now, events: more } : { ...now, ...more })
  }

  const draft = (task: string): Draft => drafts.value.get(task) ?? { text: '', files: [] }
  const keep = (task: string, part: Partial<Draft>) => { drafts.value = new Map(drafts.value).set(task, { ...draft(task), ...part }) }

  function send(task: string, text: string, files: File[]) {
    const id = newId()
    flowOutgoing.value = [...flowOutgoing.value, {
      id, author: me, task, text, at: new Date().toISOString(), error: null,
      files: files.map((file) => ({ id: newId(), file, url: file.type.startsWith('image/') ? URL.createObjectURL(file) : null })),
    }]
    void flush()
  }
  function change(id: string, error: string | null) {
    flowOutgoing.value = flowOutgoing.value.map((m) => (m.id === id ? { ...m, error } : m))
  }
  function forget(id: string) {
    for (const f of flowOutgoing.value.find((m) => m.id === id)?.files ?? []) {
      if (f.url) URL.revokeObjectURL(f.url)
      uploads.dropFlow(f.id)
    }
    flowOutgoing.value = flowOutgoing.value.filter((m) => m.id !== id)
  }
  /** A refused message given up: its files on the server are freed. */
  function discard(id: string) {
    for (const f of flowOutgoing.value.find((m) => m.id === id)?.files ?? []) api.del(`/flow/attachments/${f.id}`).catch(() => {})
    forget(id)
  }
  function again(id: string) {
    change(id, null)
    void flush()
  }

  /** Sends what waits: one message after the other within a task, tasks independently. */
  async function flush() {
    const tasks = new Set(flowOutgoing.value.filter((m) => !m.error && mine(m)).map((m) => m.task))
    await Promise.all([...tasks].filter((task) => !busy.has(task)).map(async (task) => {
      busy.add(task)
      try {
        await flow.retry()
        for (;;) {
          const m = flowOutgoing.value.find((x) => x.task === task && !x.error && mine(x))
          if (!m || flow.waitingFor(task)) break
          try {
            for (const f of m.files) await uploads.sendToFlow(f.file, task, f.id)
            if (!mine(m) || !flowOutgoing.value.includes(m)) break
            const entry = await api.post<FlowEntry>(`/flow/tasks/${task}/messages`, { id: m.id, text: m.text || null, attachments: m.files.map((f) => f.id) })
            if (!mine(m)) break
            const known = pages.value.get(task)
            if (known && !known.entries.some((e) => e.id === entry.id)) put(task, { ...known, entries: [...known.entries, entry] })
            forget(m.id)
          } catch (e) {
            if (!mine(m)) break
            // No connection, a server that is restarting or a session that ended: it stays and is sent again.
            if (!isProblem(e) || e.status === 0 || e.status === 401 || e.status === 429 || e.status >= 500) break
            const reason = errorText(e, {
              not_found: t('flow.gone'), quota_exceeded: t('drive.upload.quota'), file_too_large: t('drive.upload.tooLarge'), insufficient_storage: t('drive.upload.noSpace'),
              storage_unavailable: t('drive.upload.storageDown'), too_many_messages: t('flow.talk.full'),
            })
            change(m.id, reason)
            if (showing.value !== task) toast.add({ title: t('flow.talk.notSent'), description: reason, color: 'error' })
          }
        }
      } finally {
        busy.delete(task)
      }
    }))
  }

  /** While a Flow page is open: what waits is sent when the connection is back. */
  function follow() {
    const again = () => { if (flowOutgoing.value.some((m) => !m.error && mine(m))) void flush() }
    useEventListener(window, 'online', again)
    useIntervalFn(again, 20_000)
  }

  /** One's own message, for everybody. */
  async function remove(task: string, entry: FlowEntry, deleted: boolean) {
    await (deleted ? api.del(`/flow/tasks/${task}/messages/${entry.id}`) : api.post(`/flow/tasks/${task}/messages/${entry.id}/restore`))
    await load(task)
  }
  const link = (file: string, attachment: boolean) => api.post<{ url: string }>(`/flow/attachments/${file}/download`, { attachment })

  return {
    page: (task: string) => pages.value.get(task) ?? null,
    outgoing: (task: string) => flowOutgoing.value.filter((m) => m.task === task && mine(m)),
    draft, keep, showing, follow, load, earlier, send, flush, again, discard, remove, link, progress: uploads.flowProgress,
    contentUrl: (file: string) => `/api/cloudy/v1/flow/attachments/${file}/content`,
  }
}
