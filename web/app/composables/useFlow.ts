import { isProblem } from '~/utils/problem'
import type { FlowChanges, FlowColor, FlowHolding, FlowProject, FlowResult, FlowSprint, FlowStatus, FlowTask, Person } from '~/utils/types'

// Flow's data in this tab (D-206), loaded when a Flow page opens. What the server has said is kept apart from the
// person's changes still on their way: the screen shows both together, so a change is visible at once and a refresh
// never hides it. Changes leave one at a time, in the order they were made; without a connection they wait here and
// are sent again, and a refused one is undone and reported.
type Kind = 'tasks' | 'projects'
type Fields = Partial<FlowTask> & Partial<FlowProject>
interface Write { kind: Kind; id: string; fields: Fields; send: () => Promise<unknown>; failed?: (e: unknown) => void }
export type TaskFields = Partial<Pick<FlowTask, 'title' | 'note' | 'project' | 'sprint' | 'scheduled_on' | 'day_on' | 'priority' | 'assignees'>>

const server = { tasks: shallowRef(new Map<string, FlowTask>()), projects: shallowRef(new Map<string, FlowProject>()), sprints: shallowRef(new Map<string, FlowSprint>()) }
const statuses = shallowRef<FlowStatus[]>([])
const statusMap = computed(() => new Map(statuses.value.map((s) => [s.id, s])))
// Who can be given a task, asked for when a choice is about to be offered.
const people = shallowRef<Person[]>([])
const planForOthers = ref(false)
let asked = false
const waiting = shallowRef<Write[]>([])
const ready = ref(false)
const failed = ref(false)
const offline = ref(false)
const today = ref(isoDay(new Date()))
let owner = ''
let cursor: number | null = null
let sending: Promise<void> | null = null
// Raised when the account changes: an answer that belongs to the one before is dropped.
let turn = 0
const own = new Set<number>()

function merge<T extends { id: string; seq: number }>(into: Ref<Map<string, T>>, rows: T[], replace = false) {
  const next = replace ? new Map<string, T>() : new Map(into.value)
  for (const row of rows) if ((next.get(row.id)?.seq ?? -1) <= row.seq) next.set(row.id, row)
  into.value = next
}
/** The server sends the whole list each time: what is not in it is gone, unless it is newer than the answer. */
function replaceProjects(rows: FlowProject[], seq: number) {
  const known = server.projects.value
  const next = new Map([...known].filter(([, p]) => p.seq > seq))
  for (const row of rows) if (!next.has(row.id)) next.set(row.id, row)
  server.projects.value = next
}
function overlay<T extends FlowTask | FlowProject>(kind: Kind, base: Map<string, T>): Map<string, T> {
  const mine = waiting.value.filter((w) => w.kind === kind)
  if (!mine.length) return base
  const next = new Map(base)
  for (const w of mine) {
    // An old completed task reopened from its page is not known here until the server answers.
    if (next.has(w.id) || w.fields.created_at) next.set(w.id, { ...(next.has(w.id) ? withoutStale(next.get(w.id)!, w.fields) : {}), ...w.fields } as T)
  }
  return next
}
const taskMap = computed(() => overlay('tasks', server.tasks.value))
const projectMap = computed(() => overlay('projects', server.projects.value))
/** Archived projects: their tasks rest with them, out of every list and count. Only the project says so;
 *  the tasks stay as they were. */
const archived = computed(() => new Set([...projectMap.value.values()].filter((p) => p.archived && !p.deleted).map((p) => p.id)))
const rests = (t: FlowTask) => !!t.project && archived.value.has(t.project)
const working = computed(() => [...taskMap.value.values()].filter((t) => !rests(t)))
const tasks = computed(() => working.value.filter((t) => !t.deleted))
const projects = computed(() => [...projectMap.value.values()].filter((p) => !p.deleted).sort((a, b) => a.name.localeCompare(b.name)))
const sprints = computed(() => [...server.sprints.value.values()].filter((s) => !s.deleted).sort((a, b) => b.number - a.number))
const openSprints = computed(() => sprints.value.filter((s) => s.state !== 'ended').sort((a, b) => a.number - b.number))
/** The running sprints this person works in, the first to end first. */
const active = computed(() => openSprints.value.filter((s) => s.state === 'active' && !s.person).sort((a, b) => a.ends_on.localeCompare(b.ends_on) || a.number - b.number))
/** People given a task in the past may not be able to use Flow any more: only these can be chosen. */
const others = computed(() => people.value.filter((p) => !p.me))

watch([waiting, flowOutgoing], () => (unsentChanges.value = waiting.value.length + flowOutgoing.value.length))

function forget() {
  turn++
  owner = ''
  sending = null
  for (const map of Object.values(server)) map.value = new Map()
  waiting.value = []
  people.value = []
  statuses.value = []
  planForOthers.value = asked = false
  own.clear()
  cursor = null
  flowSearch.value = ''
  ready.value = failed.value = offline.value = false
  for (const clear of onFlowForget) clear()
}

onSignOut.add(forget)

export function useFlow() {
  const api = useApi()
  const toast = useToast()
  const errorText = useErrorText()
  const { t } = useI18n()
  const { session } = useSession()
  const me = session.value?.user.id ?? ''
  if (me && me !== owner) {
    forget()
    owner = me
  }

  // An expired session keeps the changes for the same person; nobody else's session ever sends them.
  const mine = (at: number) => at === turn && session.value?.user.id === owner

  async function loadPeople() {
    if (asked) return
    asked = true
    const at = turn
    try {
      const res = await api.get<{ people: Person[]; plan_for_others: boolean }>('/flow/people')
      if (!mine(at)) return
      people.value = res.people
      planForOthers.value = res.plan_for_others
    } catch {
      if (at === turn) asked = false // asked again at the next occasion
    }
  }
  /** Reasons given by the server, in the person's words. */
  const reasons = () => ({
    not_found: t('flow.gone'), read_only: t('flow.readOnly'), admin_required: t('flow.readOnly'), not_eligible: t('flow.notEligible'), not_in_project: t('flow.notInProject'), status_gone: t('flow.statusGone'), too_many_statuses: t('flow.tooManyStatuses'),
    task_in_sprint: t('flow.taskInSprint'), sprint_of_another: t('flow.sprintOfAnother'), sprint_ended: t('flow.sprintEnded'), project_archived: t('flow.projectArchived'), project_in_sprint: t('flow.projectInSprint'), sprint_started: t('flow.sprintStarted'),
    too_many_tasks: t('flow.tooMany'), too_many_projects: t('flow.tooManyProjects'), too_many_sprints: t('flow.tooManySprints'),
  })

  async function load() {
    const at = turn
    try {
      const res = await api.get<FlowChanges>(`/flow/changes${cursor === null ? '' : `?since=${cursor}`}`)
      if (!mine(at)) return
      merge(server.tasks, res.tasks, res.full)
      replaceProjects(res.projects, res.seq)
      merge(server.sprints, res.sprints, res.full)
      statuses.value = res.statuses
      cursor = res.seq
      own.clear()
      ready.value = true
      failed.value = false
    } catch {
      if (at === turn) failed.value = !ready.value
    }
  }

  function took(kind: Kind, res: unknown, w: Write) {
    if (res) {
      const row = res as FlowTask & FlowProject
      own.add(row.seq)
      merge(server[kind] as Ref<Map<string, FlowTask | FlowProject>>, [row])
    } else {
      // Deleted: the answer is empty.
      const row = server[kind].value.get(w.id)
      if (row) merge(server[kind] as Ref<Map<string, FlowTask | FlowProject>>, [{ ...row, deleted: true }])
    }
  }
  /** Sends what is waiting; resolves when everything left, or at the first failure. */
  function flush() {
    if (sending) return sending
    const at = turn
    sending = send(at).finally(() => at === turn && (sending = null))
    return sending
  }
  async function send(at: number) {
    while (mine(at) && waiting.value.length) {
      const w = waiting.value[0]!
      try {
        const res = await w.send()
        if (at !== turn) return
        took(w.kind, res, w)
        offline.value = false
      } catch (e) {
        if (at !== turn) return
        if (isProblem(e) && (e.status === 0 || e.status === 429 || e.status >= 500)) {
          offline.value = true // kept, and sent again
          break
        }
        if (!isProblem(e)) break // the page is being left
        // The session ended, or Flow is turned off for now: kept too.
        if (e.status === 401 || e.code === 'app_disabled' || e.code === 'app_access_denied') break
        toast.add({ title: errorText(e, reasons()), color: 'error' })
        w.failed?.(e)
      }
      waiting.value = waiting.value.slice(1)
    }
  }
  function write(w: Write) {
    waiting.value = [...waiting.value, w]
    flush()
  }

  // --- tasks -----------------------------------------------------------------------------------------------
  // The screen shows the people, the server receives their ids.
  const body = (fields: TaskFields) => (fields.assignees ? { ...fields, assignees: fields.assignees.map((p) => p.id) } : fields)
  function patchTask(id: string, fields: TaskFields) {
    // Moving a task can end what this person sees of a project, or of the task itself.
    const send = () => api.patch(`/flow/tasks/${id}`, body(fields))
    write({ kind: 'tasks', id, fields, send: 'project' in fields ? reloading(send) : send })
  }
  /** `at`: when it was completed, given back by undoing a reopening. */
  function setDone(id: string, done: boolean, at = new Date().toISOString()) {
    // Reopened, it is again in the status it had.
    const status = done ? 'done' : taskMap.value.get(id)?.open_status ?? 'todo'
    write({ kind: 'tasks', id, fields: { status, done_at: done ? at : null }, send: () => api.patch(`/flow/tasks/${id}`, done ? { done, done_at: at } : { done }) })
  }
  /** "Completed" and the circle are the same thing. */
  function setStatus(id: string, status: string) {
    if (status === 'done') return setDone(id, true)
    write({ kind: 'tasks', id, fields: { status, open_status: status, done_at: null }, send: () => api.patch(`/flow/tasks/${id}`, { status }) })
  }
  /** Administrators: the list everybody chooses from. The server answers with all of it. */
  async function changeStatuses(call: (a: typeof api) => Promise<{ statuses: FlowStatus[] }>) {
    const at = turn
    try {
      const res = await call(api)
      if (mine(at)) statuses.value = res.statuses
      return true
    } catch (e) {
      if (mine(at)) toast.add({ title: errorText(e, reasons()), color: 'error' })
      return false
    }
  }
  function setDeleted(id: string, deleted: boolean) {
    write({ kind: 'tasks', id, fields: { deleted }, send: () => (deleted ? api.del(`/flow/tasks/${id}`) : api.post(`/flow/tasks/${id}/restore`)) })
  }
  function addTask(fields: TaskFields & { title: string }) {
    const id = newId()
    const now = new Date().toISOString()
    const row: FlowTask = { id, mine: true, owner: null, assignees: [], in_other_sprint: false, note: null, project: null, sprint: null, scheduled_on: null, day_on: null, priority: 0, status: 'todo', open_status: 'todo', messages: 0, activity: 0, done_at: null, created_at: now, updated_at: now, seq: 0, deleted: false, ...fields }
    write({ kind: 'tasks', id, fields: row, send: () => api.post('/flow/tasks', { id, ...body(fields) }) })
    return row
  }

  // --- projects --------------------------------------------------------------------------------------------
  const reloading = (send: () => Promise<unknown>) => async () => {
    const res = await send()
    await load()
    return res
  }
  const ids = <T extends { members?: Person[] }>(fields: T) => (fields.members ? { ...fields, members: fields.members.map((p) => p.id) } : fields)
  function addProject(name: string, color: FlowColor, members: Person[] = []) {
    const id = newId()
    const row: FlowProject = { id, name, color, archived: false, access: 'full', mine: true, manage: true, owner: null, members, created_at: new Date().toISOString(), seq: 0, deleted: false }
    write({ kind: 'projects', id, fields: row, send: () => api.post('/flow/projects', ids({ id, name, color, members })) })
    return row
  }
  function patchProject(id: string, fields: Partial<Pick<FlowProject, 'name' | 'color' | 'archived' | 'members'>>) {
    const send = () => api.patch(`/flow/projects/${id}`, ids(fields))
    // Brought back, its tasks come from the server again.
    write({ kind: 'projects', id, fields, send: fields.members || 'archived' in fields ? reloading(send) : send })
  }
  /** The open sprints that keep a project from being archived. The server knows them all; without a connection, those
   * known here, and it decides once the change is sent. */
  async function holding(project: string): Promise<FlowHolding[]> {
    await flush()
    if (!waiting.value.length) {
      try {
        return (await api.get<{ sprints: FlowHolding[] }>(`/flow/projects/${project}/sprints`)).sprints
      } catch (e) {
        if (isProblem(e) && e.status) throw e
      }
    }
    const found = new Map<string, FlowHolding>()
    for (const x of tasks.value.filter((x) => x.project === project)) {
      const sprint = openSprints.value.find((s) => s.id === x.sprint) ?? null
      if (!sprint && !x.in_other_sprint) continue
      const person = sprint ? sprint.person : x.assignees.find((p) => !p.me) ?? x.owner
      const key = sprint?.id ?? person?.id ?? ''
      const row = found.get(key) ?? { sprint, person, state: sprint?.state === 'draft' ? 'draft' : 'active', tasks: 0 }
      found.set(key, { ...row, tasks: row.tasks + 1 })
    }
    return [...found.values()]
  }
  /** Tasks of an archived project, read in pages when it is opened. Returns where the next page starts. */
  async function loadArchived(project: string, state: 'open' | 'done', after?: string | null) {
    const at = turn
    const res = await api.post<{ tasks: FlowTask[]; next: string | null }>('/flow/tasks/search', { state, project, limit: 100, ...(after ? { after } : {}) })
    if (mine(at)) merge(server.tasks, res.tasks)
    return res.next
  }
  function removeProject(id: string) {
    write({ kind: 'projects', id, fields: { deleted: true }, send: async () => { await api.del(`/flow/projects/${id}`); await load() } })
  }

  // --- sprints: the server decides (one running, one prepared), so the screen waits for its answer --------------
  async function sprintCall<T>(call: () => Promise<T>): Promise<T | null> {
    const at = turn
    try {
      const res = await call()
      if (!mine(at)) return null
      await load()
      return res
    } catch (e) {
      if (!mine(at)) return null
      toast.add({ title: errorText(e, reasons()), color: 'error' })
      await load()
      return null
    }
  }
  const sprintApi = {
    create: (body: { id: string; person: string | null; name: string | null; starts_on: string; ends_on: string; time_zone: string }) => sprintCall(() => api.post<FlowSprint>('/flow/sprints', body)),
    update: (id: string, body: Record<string, unknown>) => sprintCall(() => api.patch<FlowSprint>(`/flow/sprints/${id}`, body)),
    remove: (id: string) => sprintCall(async () => { await api.del(`/flow/sprints/${id}`); return true }),
    setTasks: (id: string, add: string[], remove: string[] = []) => sprintCall(() => api.post<FlowChanges>(`/flow/sprints/${id}/tasks`, { add, remove })),
    start: (id: string, ends_on: string) => sprintCall(() => api.post<FlowSprint>(`/flow/sprints/${id}/start`, { ends_on, time_zone: deviceZone() })),
    end: (id: string) => sprintCall(() => api.post<FlowResult>(`/flow/sprints/${id}/end`)),
    result: (id: string) => api.get<FlowResult>(`/flow/sprints/${id}/result`),
  }

  /** For the page that shows Flow: loads, follows changes from other devices, the day and the connection. */
  function follow() {
    let timer: ReturnType<typeof setTimeout> | undefined
    useAppEvent('flow_changed', (data) => {
      clearTimeout(timer)
      timer = setTimeout(() => own.has(Number(data.seq)) || load(), 300)
    })
    // What happened while the live connection was down.
    watch(useNotifications().live, (on) => { if (on && ready.value) load() })
    const refresh = () => {
      today.value = isoDay(new Date())
      if (document.visibilityState === 'visible') flush().then(load)
    }
    const again = () => waiting.value.length && flush()
    const leaving = (e: BeforeUnloadEvent) => unsentChanges.value && e.preventDefault()
    useUnloadGuard(() => unsentChanges.value > 0)
    let clock: ReturnType<typeof setInterval> | undefined
    onMounted(() => {
      load()
      document.addEventListener('visibilitychange', refresh)
      window.addEventListener('online', refresh)
      window.addEventListener('beforeunload', leaving)
      clock = setInterval(() => {
        today.value = isoDay(new Date())
        again()
      }, 30_000)
    })
    onBeforeUnmount(() => {
      clearTimeout(timer)
      clearInterval(clock)
      document.removeEventListener('visibilitychange', refresh)
      window.removeEventListener('online', refresh)
      window.removeEventListener('beforeunload', leaving)
    })
  }

  return {
    ready, failed, offline, today, search: flowSearch, tasks, working, rests, taskMap, projects, projectMap, sprints, openSprints, active, statuses, statusMap, people, others, planForOthers, unsent: unsentChanges,
    load, loadPeople, retry: flush, follow, addTask, patchTask, setDone, setStatus, changeStatuses, setDeleted, waitingFor: (id: string) => waiting.value.some((w) => w.id === id), addProject, patchProject, holding, loadArchived, removeProject, sprint: sprintApi,
  }
}
