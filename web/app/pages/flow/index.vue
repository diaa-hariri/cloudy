<script setup lang="ts">
import type { DropdownMenuItem } from '@nuxt/ui'
import { useEventListener } from '@vueuse/core'
import type { FlowHolding, FlowSprint, FlowTask, NavItem, Person } from '~/utils/types'

// Flow (D-206, design "Flow"): personal tasks, projects and sprints. What is shown is in the address:
// /flow is My Day, ?view=all|projects|sprints|done|deleted, ?project=, ?result= (an ended sprint), ?plan (=<draft>),
// ?sprint= (a running one), ?task=.
// Words searched for are not: servers log addresses.
// The open task is beside the list on wide screens and in a sheet below; My Day shows the sprint there otherwise.
definePageMeta({ layout: 'app' })
type View = 'day' | 'all' | 'projects' | 'sprints' | 'done' | 'deleted'
const { t } = useI18n()
const route = useRoute()
const router = useRouter()
const toast = useToast()
const errorText = useErrorText()
const f = useFormat()
const flow = useFlow()
const NuxtLink = resolveComponent('NuxtLink')
const text = useFlowText()
flow.follow()
useFlowActivity().follow()
const { today, active } = flow
const phone = useMediaQuery('(max-width: 1279px)')
useHead({ title: () => t('apps.flow.name') })

const project = computed(() => flow.projects.value.find((p) => p.id === route.query.project) ?? null)
const view = computed<View>(() => (route.query.project ? 'projects' : (['all', 'projects', 'sprints', 'done', 'deleted'] as const).find((v) => v === route.query.view) ?? 'day'))
const planning = computed(() => view.value === 'sprints' && 'plan' in route.query)
const result = computed(() => (view.value === 'sprints' ? (flow.sprints.value.find((s) => s.id === route.query.result && s.state === 'ended') ?? null) : null))
// Running sprints: this person's own work first, then those they prepared for someone.
const running = computed(() => [...active.value, ...flow.openSprints.value.filter((s) => s.state === 'active' && s.person)])
const sprint = computed(() => (view.value === 'sprints' && !planning.value ? (running.value.find((s) => s.id === route.query.sprint) ?? running.value[0] ?? null) : null))
const draft = computed(() => flow.openSprints.value.find((s) => s.id === route.query.plan && s.state === 'draft') ?? null)
const query = computed(() => (view.value === 'all' ? flow.search.value : ''))
const count = ref({ open: 0, done: 0 })

// --- the open task -----------------------------------------------------------------------------------------
const kept = shallowRef<FlowTask | null>(null) // an older completed task is not in the store
const task = computed(() => {
  const id = route.query.task as string | undefined
  if (!id) return null
  const known = flow.taskMap.value.get(id) ?? (kept.value?.id === id ? kept.value : null)
  return known && !known.deleted ? known : null
})
function open(x: FlowTask | null) {
  if (x && document.activeElement instanceof HTMLElement) opener = document.activeElement
  kept.value = x
  router.replace({ query: { ...route.query, task: x && x.id !== route.query.task ? x.id : undefined } })
}
const sheet = computed({ get: () => phone.value && !!task.value, set: (v) => v || open(null) })

// Beside the list, the open task closes like the sheet does: a click outside it, or Escape. What was being written is
// saved as it closes. A press that starts inside (selecting text) is not a click outside; one that opens another task
// or leads elsewhere is left to do that.
const editor = useTemplateRef<HTMLElement>('editor')
let outside = false
let moving = false
let opener: HTMLElement | null = null
onUnmounted(router.beforeEach(() => { moving = true }))
onUnmounted(router.afterEach(() => { moving = false }))
const beyond = (e: Event) => !!editor.value && !e.composedPath().includes(editor.value)
// A menu, a list or a window opened from the editor is part of it.
const LAYERS = '[role=menu], [role=dialog], [role=listbox]'
useEventListener(document, 'pointerdown', (e) => { outside = beyond(e) && !document.querySelector(LAYERS) }, { capture: true })
useEventListener(document, 'click', (e) => {
  const close = outside && beyond(e)
  outside = false
  if (close) setTimeout(() => { if (!moving && editor.value) open(null) })
}, { capture: true })
useEventListener(document, 'keydown', (e) => {
  if (e.key !== 'Escape' || e.isComposing || e.defaultPrevented || !editor.value || document.querySelector(LAYERS)) return
  const back = editor.value.contains(document.activeElement) ? opener : null
  open(null)
  back?.focus()
})
const undo = (run: () => void) => ({ duration: 5000, actions: [{ label: t('common.undo'), onClick: run }] })
function toggle(x: FlowTask) {
  const done = !x.done_at
  flow.setDone(x.id, done)
  toast.add({ title: done ? t('flow.doneToast') : t('flow.reopened'), description: x.title, icon: done ? 'i-lucide-circle-check' : 'i-lucide-rotate-ccw', ...undo(() => flow.setDone(x.id, !done, x.done_at ?? undefined)) })
}
function remove(x: FlowTask) {
  if (route.query.task) open(null)
  flow.setDeleted(x.id, true)
  toast.add({ title: t('flow.deletedToast'), description: x.title, icon: 'i-lucide-trash-2', ...undo(() => flow.setDeleted(x.id, false)) })
}
// The sun of a row: into My Day, or out of it. A task dated today is there by its date.
function sun(x: FlowTask) {
  if (!inDay(x, today.value)) return toDay([x])
  if (myDate(x) === today.value) {
    if (x.day_on === today.value) flow.patchTask(x.id, { day_on: null }) // put there by hand too: only that ends
    return toast.add({ title: t('flow.dayByDate'), icon: 'i-lucide-calendar', duration: 5000 })
  }
  flow.patchTask(x.id, { day_on: null })
  toast.add({ title: t('flow.outOfDay'), description: x.title, icon: 'i-lucide-sun', ...undo(() => flow.patchTask(x.id, { day_on: today.value })) })
}
function toDay(list: FlowTask[]) {
  const before = list.map((x) => ({ id: x.id, day_on: x.day_on }))
  for (const x of list) flow.patchTask(x.id, { day_on: today.value })
  toast.add({ title: t('flow.addedToDay', { count: list.length }, list.length), description: t('flow.dateKept'), icon: 'i-lucide-sun', ...undo(() => before.forEach((b) => flow.patchTask(b.id, { day_on: b.day_on }))) })
}

// --- projects ----------------------------------------------------------------------------------------------
const projectOpen = ref(false)
const editing = ref(false)
const shaping = ref(false)
const deleting = ref(false)
const segment = ref<'open' | 'done'>('open')
// An archived project shows its own tasks; nothing else does.
const inProject = computed(() => (project.value ? [...flow.taskMap.value.values()].filter((x) => x.project === project.value!.id && !x.deleted).sort(byDate) : []))
const projectLists = computed(() => ({ open: inProject.value.filter((x) => !x.done_at), done: inProject.value.filter((x) => x.done_at).sort((a, b) => b.done_at!.localeCompare(a.done_at!)) }))
watch(() => route.query.project, () => (segment.value = 'open'))
// The tasks of an archived project come in pages: undefined before the first one, null after the last.
const pages = ref<Record<'open' | 'done', string | null | undefined>>({ open: null, done: null })
const reading = ref(false)
async function read(state: 'open' | 'done') {
  const id = project.value!.id
  const next = await flow.loadArchived(id, state, pages.value[state])
  if (project.value?.id === id && project.value.archived) pages.value = { ...pages.value, [state]: next }
}
async function readMore(states: ('open' | 'done')[]) {
  reading.value = true
  try {
    await Promise.all(states.map(read))
  } catch (e) {
    toast.add({ title: errorText(e), color: 'error' })
  } finally {
    reading.value = false
  }
}
watch(() => (project.value?.archived ? project.value.id : null), (id) => {
  pages.value = id ? { open: undefined, done: undefined } : { open: null, done: null }
  if (id) void readMore(['open', 'done'])
}, { immediate: true })
const projectMenu = computed<DropdownMenuItem[][]>(() => !project.value?.manage ? [] : [
  [{ label: t('flow.editProject'), icon: 'i-lucide-pencil', onSelect: () => { editing.value = true; projectOpen.value = true } }, { label: project.value?.archived ? t('flow.unarchive') : t('flow.archive'), icon: 'i-lucide-archive', onSelect: askArchive }],
  project.value.mine ? [{ label: t('flow.deleteProject'), icon: 'i-lucide-trash-2', color: 'error' as const, onSelect: () => { deleting.value = true } }] : [],
])
function newProject() {
  editing.value = false
  projectOpen.value = true
}
// An open sprint holds a project back: it is ended, or the tasks are taken out of it, by the person and never by
// archiving. Unfinished tasks are only mentioned.
const archiving = ref(false)
const blocked = ref(false)
const holding = shallowRef<FlowHolding[]>([])
const toFinish = computed(() => (project.value ? flow.tasks.value.filter((x) => x.project === project.value!.id && !x.done_at).length : 0))
async function askArchive() {
  const p = project.value!
  if (p.archived) return archive()
  try {
    const found = await flow.holding(p.id)
    if (project.value?.id !== p.id) return
    holding.value = found
    if (found.length) blocked.value = true
    else if (toFinish.value) archiving.value = true
    else archive()
  } catch (e) {
    toast.add({ title: errorText(e), color: 'error' })
  }
}
const openHolding = (s: FlowSprint) => `/flow?view=sprints${s.state === 'active' ? `&sprint=${s.id}` : s.manage ? `&plan=${s.id}` : ''}`
function archive() {
  archiving.value = false
  const p = project.value!
  flow.patchProject(p.id, { archived: !p.archived })
  toast.add({ title: p.archived ? t('flow.unarchived', { name: p.name }) : t('flow.archivedToast', { name: p.name }), icon: 'i-lucide-archive', ...undo(() => flow.patchProject(p.id, { archived: p.archived })) })
  if (!p.archived) navigateTo('/flow?view=projects')
}
function removeProject() {
  deleting.value = false
  flow.removeProject(project.value!.id)
  navigateTo('/flow?view=projects')
}

// --- sprint ------------------------------------------------------------------------------------------------
const carry = ref<string[]>([])
const planFor = shallowRef<Person | null>(null)
function plan(of: FlowSprint | null, ids: string[] = [], person: Person | null = null) {
  carry.value = ids
  planFor.value = person
  navigateTo(`/flow?view=sprints&plan${of ? `=${of.id}` : ''}`)
}
const choosing = ref<'day' | 'sprint' | null>(null)
const chosen = ref<string[]>([])
watch(choosing, () => (chosen.value = []))
const candidates = computed(() => {
  const s = sprint.value
  if (choosing.value === 'day') return flow.tasks.value.filter((x) => !x.done_at && mySprints.value.has(x.sprint!) && !inDay(x, today.value)).sort(byDate)
  return choosing.value && s ? flow.tasks.value.filter((x) => !x.done_at && x.sprint !== s.id && doneBy(x, s.person)).sort(byDate) : []
})
const mySprints = computed(() => new Set(active.value.map((s) => s.id)))
function taken(x: FlowTask) {
  if (choosing.value !== 'sprint') return null
  if (x.in_other_sprint) return t('flow.inOtherSprint')
  const s = flow.openSprints.value.find((y) => y.id === x.sprint)
  return s ? t('flow.inSprint', { sprint: text.sprint(s) }) : null
}
async function choose() {
  const mode = choosing.value
  const ids = chosen.value
  const list = candidates.value.filter((x) => ids.includes(x.id))
  choosing.value = null
  if (mode === 'day') toDay(list)
  else {
    const id = sprint.value!.id
    await flow.retry()
    if (await flow.sprint.setTasks(id, ids)) toast.add({ title: t('flow.sprint.added', { count: ids.length }, ids.length), icon: 'i-lucide-circle-check', duration: 5000 })
  }
}
const sprintLeft = computed(() => flow.tasks.value.filter((x) => !x.done_at && mySprints.value.has(x.sprint!)).sort(byDate))

// --- frame -------------------------------------------------------------------------------------------------
const composer = ref<{ focus: () => void } | null>(null)
const canAdd = computed(() => view.value === 'day' || view.value === 'all' || (!!project.value && !project.value.archived && project.value.access === 'full'))
async function add() {
  if (!canAdd.value) await navigateTo('/flow')
  await nextTick()
  composer.value?.focus()
}
const unfinished = computed(() => flow.tasks.value.filter((x) => !x.done_at))
const nav = computed<NavItem[]>(() => {
  const n = (v: number) => (v ? f.number(v) : undefined)
  const [s, more] = active.value
  return [
    { label: t('flow.nav.day'), icon: 'i-lucide-sun', to: '/flow', current: view.value === 'day', badge: n(unfinished.value.filter((x) => inDay(x, today.value)).length) },
    { label: t('flow.nav.all'), icon: 'i-lucide-list-checks', to: '/flow?view=all', current: ['all', 'done', 'deleted'].includes(view.value), badge: n(unfinished.value.length) },
    { label: t('flow.nav.sprints'), icon: 'i-cloudy-track', to: '/flow?view=sprints', current: view.value === 'sprints', badge: more ? n(active.value.length) : s ? t('flow.sprint.dayShort', { n: Math.max(1, daysBetween(s.starts_on, today.value) + 1) }) : undefined },
    { label: t('flow.nav.projects'), icon: 'i-lucide-layout-grid', to: '/flow?view=projects', current: view.value === 'projects' && !project.value },
  ]
})
const tabs = computed<NavItem[]>(() => nav.value.map((x, i) => ({ ...x, badge: undefined, current: i === 3 ? view.value === 'projects' : x.current })))
const title = computed(() =>
  project.value ? project.value.name
    : planning.value ? t('flow.sprint.planTitle')
      : result.value ? text.sprint(result.value)
        : view.value === 'all' ? t('flow.allTitle') : t(`flow.nav.${view.value}`),
)
const dayCount = computed(() => {
  const mine = flow.tasks.value.filter((x) => ofDay(x, today.value))
  return { total: mine.length, done: mine.filter((x) => x.done_at).length }
})
const subtitle = computed(() => {
  if (project.value) return [pages.value.open === null && t('flow.toDo', { count: projectLists.value.open.length }, projectLists.value.open.length), project.value.owner && t('flow.from', { name: project.value.owner.name || project.value.owner.initials }), project.value.archived && t('flow.archivedOne')].filter(Boolean).join(' · ')
  if (result.value) return text.range(result.value.starts_on, result.value.ends_on)
  if (view.value === 'day') return [text.long(today.value), dayCount.value.total ? t('flow.dayProgress', dayCount.value, dayCount.value.done) : t('flow.nothingToday')].join(' · ')
  if (view.value === 'all') return `${t('flow.toDo', { count: count.value.open }, count.value.open)} · ${t('flow.doneCount', { count: count.value.done }, count.value.done)}`
  if (view.value === 'deleted') return t('flow.deletedHelp')
  return ''
})
const back = computed(() => (project.value ? '/flow?view=projects' : planning.value || result.value ? '/flow?view=sprints' : view.value === 'done' || view.value === 'deleted' ? '/flow?view=all' : null))
</script>

<template>
  <AppGate app="flow">
    <AppFrame :title="$t('apps.flow.name')" :items="nav" :tabs="tabs">
      <template #sidebar>
        <div class="flex flex-col gap-0.5">
          <p class="px-3.5 pb-1.5 text-[11.5px] font-semibold uppercase tracking-[0.08em] text-(--ui-text-dimmed)">{{ $t('flow.nav.projects') }}</p>
          <NuxtLink v-for="p in flow.projects.value.filter((x) => !x.archived)" :key="p.id" :to="`/flow?project=${p.id}`" class="flex min-h-11 items-center gap-3 rounded-control px-3.5 text-[15px]" :class="project?.id === p.id ? 'bg-(--ui-bg-elevated) font-medium text-(--ui-text-highlighted)' : 'text-(--ui-text) hover:bg-(--ui-bg-elevated)'" :aria-current="project?.id === p.id ? 'page' : undefined"><FlowInitial :name="p.name" :color="p.color" /><span class="truncate"><bdi>{{ p.name }}</bdi></span></NuxtLink>
          <button type="button" class="flex min-h-11 items-center gap-3 rounded-control px-3.5 text-start text-[15px] text-(--ui-text-muted) hover:bg-(--ui-bg-elevated)" @click="newProject"><UIcon name="i-lucide-plus" class="size-5" />{{ $t('flow.newProject') }}</button>
        </div>
      </template>
      <template #actions>
        <UButton icon="i-lucide-plus" color="neutral" @click="add">{{ $t('flow.newTask') }}</UButton>
      </template>
      <template #toolbar>
        <UButton v-if="back" :to="back" icon="i-lucide-chevron-left" color="neutral" variant="ghost" class="-ms-2 rtl:[&_svg]:rotate-180" :aria-label="$t('common.back')" />
        <FlowInitial v-if="project" :name="project.name" :color="project.color" size="lg" />
        <div class="min-w-0 flex-1">
          <h1><bdi>{{ title }}</bdi></h1>
          <p v-if="subtitle">{{ subtitle }}</p>
        </div>
        <UButton v-if="view === 'sprints' && !planning && !result && flow.openSprints.value.length" color="neutral" variant="outline" icon="i-lucide-plus" @click="plan(null)">{{ $t('flow.sprint.new') }}</UButton>
        <FlowPeople v-if="project?.members.length" :people="project.members" :label="$t('flow.members')" />
        <UDropdownMenu v-if="projectMenu.length" :items="projectMenu"><UButton icon="i-lucide-ellipsis" color="neutral" variant="outline" :aria-label="$t('flow.projectActions')" /></UDropdownMenu>
      </template>

      <div v-if="flow.offline.value" class="mb-5 flex flex-wrap items-center gap-3 rounded-2xl bg-(--cloudy-flow-sun-tint) px-4 py-3 text-[14.5px] text-(--cloudy-flow-sun-text)" role="status">
        <UIcon name="i-lucide-cloud-off" class="size-5 shrink-0" /><span class="min-w-0 flex-1">{{ $t('flow.unsent', { count: flow.unsent.value }, flow.unsent.value) }}</span>
        <UButton size="sm" color="neutral" variant="outline" @click="flow.retry()">{{ $t('common.retry') }}</UButton>
      </div>

      <div v-if="flow.failed.value" class="flex flex-col items-center gap-3 py-16 text-center">
        <UIcon name="i-lucide-cloud-off" class="size-10 text-(--ui-text-dimmed)" /><p class="text-(--ui-text-muted)">{{ $t('common.loadFailed') }}</p>
        <UButton color="neutral" variant="outline" @click="flow.load()">{{ $t('common.retry') }}</UButton>
      </div>
      <div v-else-if="!flow.ready.value" class="flex max-w-3xl flex-col gap-2" role="status" :aria-label="$t('common.loading')"><div v-for="n in 5" :key="n" class="sk h-16 rounded-2xl bg-(--ui-bg-elevated)" /></div>
      <div v-else class="grid gap-8" :class="!phone && (task || (view === 'day' && active.length)) ? 'xl:grid-cols-[minmax(0,1fr)_360px]' : ''">
        <div class="min-w-0">
          <FlowDayView v-if="view === 'day'" :selected="task?.id" @toggle="toggle" @open="open" @day="(list) => (list.length === 1 ? sun(list[0]!) : toDay(list))" @choose="choosing = 'day'" @result="(id) => navigateTo(`/flow?view=sprints&result=${id}`)" />
          <FlowAllView v-else-if="view === 'all'" :query="query" :selected="task?.id" @toggle="toggle" @open="open" @day="sun" @count="(n) => (count = n)" @clear="flow.search.value = ''" />
          <LazyFlowPastView v-else-if="view === 'done' || view === 'deleted'" :state="view" @open="open" @toggle="toggle" @day="sun" />
          <template v-else-if="view === 'sprints'">
            <LazyFlowSprintPlan v-if="planning" :key="String(route.query.plan ?? '')" :draft="draft" :person="planFor" :carry="carry" @close="navigateTo('/flow?view=sprints')" />
            <LazyFlowSprintResult v-else-if="result" :id="result.id" @plan="(ids, person) => plan(null, ids, person)" />
            <LazyFlowSprintsView v-else :key="sprint?.id" :running="running" :active="sprint" :selected="task?.id" @toggle="toggle" @open="open" @day="sun" @plan="(s) => plan(s)" @add="choosing = 'sprint'" />
          </template>
          <div v-else-if="project" class="flex flex-col gap-5">
            <p v-if="project.access === 'limited'" class="flex items-start gap-2.5 rounded-2xl bg-(--ui-bg-elevated) px-4 py-3 text-[14.5px] text-(--ui-text)"><UIcon name="i-lucide-eye-off" class="mt-0.5 size-4.5 shrink-0 text-(--ui-text-muted)" />{{ $t('flow.limitedHint') }}</p>
            <div class="grid max-w-md grid-cols-2 gap-1 rounded-2xl bg-(--ui-bg-elevated) p-1" role="group" :aria-label="project.name">
              <button v-for="s in (['open', 'done'] as const)" :key="s" type="button" class="min-h-11 rounded-xl text-[15px] font-medium" :class="segment === s ? 'bg-(--ui-bg) text-(--ui-text-highlighted) shadow-sm' : 'text-(--ui-text-muted)'" :aria-pressed="segment === s" @click="segment = s">{{ s === 'open' ? $t('flow.toDoTitle') : $t('flow.doneTitle') }}<template v-if="pages[s] === null"> · {{ projectLists[s].length }}</template></button>
            </div>
            <p v-if="project.archived" class="flex flex-wrap items-center gap-x-3 gap-y-2 rounded-2xl bg-(--ui-bg-elevated) px-4 py-3 text-[14.5px] text-(--ui-text)"><UIcon name="i-lucide-archive" class="size-4.5 shrink-0 text-(--ui-text-muted)" /><span class="min-w-48 flex-1">{{ $t('flow.archivedHint') }}</span><UButton v-if="project.manage" size="sm" color="neutral" variant="outline" @click="archive">{{ $t('flow.unarchive') }}</UButton></p>
            <FlowList v-if="projectLists[segment].length" :tasks="projectLists[segment]" :label="project.name" hide-project :selected="task?.id" @toggle="toggle" @open="open" @day="sun" />
            <div v-else-if="reading" class="sk h-16 rounded-2xl bg-(--ui-bg-elevated)" role="status" :aria-label="$t('common.loading')" />
            <p v-else-if="pages[segment] === null" class="py-10 text-center text-(--ui-text-muted)">{{ segment === 'open' ? $t('flow.projectEmpty') : $t('flow.projectNothingDone') }}</p>
            <UButton v-if="pages[segment] !== null && !(reading && !projectLists[segment].length)" class="self-center" color="neutral" variant="outline" :loading="reading" @click="readMore([segment])">{{ $t('flow.more') }}</UButton>
          </div>
          <LazyFlowProjectsView v-else @create="newProject" />
          <FlowComposer v-if="canAdd" ref="composer" class="mt-5" :project="project?.id" :day="view === 'day'" />
        </div>

        <aside v-if="!phone && task" ref="editor" class="self-start rounded-[22px] border border-(--ui-border) bg-(--ui-bg) p-5 xl:sticky xl:top-[calc(var(--cloudy-topbar)+24px)] xl:max-h-[calc(100dvh-var(--cloudy-topbar)-48px)] xl:overflow-y-auto" :aria-label="$t('flow.taskDetails')">
          <FlowTaskSheet :task="task" @toggle="toggle(task)" @remove="remove(task)" @close="open(null)" @statuses="shaping = true" />
        </aside>
        <aside v-else-if="!phone && view === 'day' && active.length" class="flex flex-col gap-5 self-start" :aria-label="$t(active.length > 1 ? 'flow.sprint.currentAll' : 'flow.sprint.current')">
          <FlowSprintSummary v-if="active.length === 1" :sprint="active[0]!" />
          <FlowSprintCard v-for="s in active.length > 1 ? active : []" :key="s.id" :sprint="s" />
          <section v-if="sprintLeft.length" aria-labelledby="flow-left">
            <h3 id="flow-left" class="mb-2 text-[13px] font-semibold text-(--ui-text-muted)">{{ $t('flow.sprint.toDoIn') }}</h3>
            <FlowList :tasks="sprintLeft" :label="$t('flow.sprint.toDoIn')" :hide-sprint="active.length === 1" @toggle="toggle" @open="open" @day="sun" />
          </section>
        </aside>
      </div>
    </AppFrame>

    <USlideover v-model:open="sheet" side="bottom" :title="$t('flow.taskDetails')" :ui="{ content: 'max-h-[88dvh] rounded-t-[26px]', header: 'min-h-0 py-3' }">
      <template #body><div v-if="task" data-app="flow"><FlowTaskSheet :task="task" @toggle="toggle(task); open(null)" @remove="remove(task)" @close="open(null)" @statuses="shaping = true" /></div></template>
    </USlideover>
    <UModal :open="!!choosing" :title="choosing === 'day' ? $t('flow.chooseFromSprint') : $t('flow.sprint.addTasks')" :ui="{ body: 'max-h-[60dvh] overflow-y-auto' }" @update:open="(v) => !v && (choosing = null)">
      <template #body><div data-app="flow"><LazyFlowPickTasks v-if="choosing" v-model="chosen" :tasks="candidates" :by-sprint="choosing === 'day'" :blocked="taken" :empty="choosing === 'sprint' && sprint?.person ? $t('flow.sprint.nothingGiven', { name: sprint.person.name.split(' ')[0] }) : undefined" /></div></template>
      <template #footer>
        <UButton color="neutral" :disabled="!chosen.length" @click="choose">{{ choosing === 'day' ? $t('flow.addToDay') : $t('flow.sprint.addTasks') }}<template v-if="chosen.length"> · {{ chosen.length }}</template></UButton>
        <UButton color="neutral" variant="ghost" @click="choosing = null">{{ $t('common.cancel') }}</UButton>
      </template>
    </UModal>
    <LazyFlowStatusDialog v-if="shaping" v-model:open="shaping" />
    <FlowProjectDialog v-model:open="projectOpen" :project="editing ? project : null" @saved="(p) => navigateTo(`/flow?project=${p.id}`)" />
    <UModal v-model:open="archiving" :title="$t('flow.archiveTitle', { name: project?.name })" :description="$t('flow.archiveBody')">
      <template #body>
        <p class="flex items-start gap-2.5 text-[15px] text-(--ui-text)"><UIcon name="i-lucide-circle" class="mt-0.5 size-4.5 shrink-0 text-(--ui-text-muted)" />{{ $t('flow.archiveOpen', { count: toFinish }, toFinish) }}</p>
      </template>
      <template #footer>
        <UButton color="neutral" @click="archive">{{ $t('flow.archive') }}</UButton>
        <UButton color="neutral" variant="ghost" @click="archiving = false">{{ $t('common.cancel') }}</UButton>
      </template>
    </UModal>
    <UModal v-model:open="blocked" :title="$t('flow.archiveBlockedTitle', { name: project?.name })" :description="$t('flow.archiveBlockedBody')">
      <template #body>
        <ul class="-my-1 flex flex-col divide-y divide-(--ui-border)">
          <li v-for="(h, i) in holding" :key="h.sprint?.id ?? i">
            <component :is="h.sprint ? NuxtLink : 'div'" :to="h.sprint ? openHolding(h.sprint) : undefined" class="flex min-h-13 items-center gap-3 rounded-lg py-2 text-[15px]" :class="h.sprint ? 'hover:text-(--ui-text-highlighted)' : ''" @click="h.sprint && (blocked = false)">
              <UIcon name="i-cloudy-track" class="size-5 shrink-0 text-(--ui-text-muted)" />
              <span class="min-w-0 flex-1">
                <span class="block truncate font-medium text-(--ui-text-highlighted)">{{ h.sprint ? text.sprintOf(h.sprint) : $t('flow.archiveBlockedOther', { name: h.person?.name || '?' }) }}</span>
                <span class="block text-[13px] text-(--ui-text-muted)">{{ [h.state === 'draft' ? $t('flow.sprint.draft') : $t('flow.sprint.current'), $t('flow.archiveBlockedTasks', { count: h.tasks }, h.tasks), !h.sprint && $t('flow.archiveBlockedAsk')].filter(Boolean).join(' · ') }}</span>
              </span>
              <UIcon v-if="h.sprint" name="i-lucide-chevron-right" class="size-4.5 shrink-0 text-(--ui-text-muted) rtl:rotate-180" />
            </component>
          </li>
        </ul>
      </template>
      <template #footer>
        <UButton color="neutral" @click="blocked = false">{{ $t('common.close') }}</UButton>
      </template>
    </UModal>
    <UModal v-model:open="deleting" :title="$t('flow.deleteProjectTitle', { name: project?.name })" :description="$t('flow.deleteProjectBody')">
      <template #footer>
        <UButton color="error" @click="removeProject">{{ $t('flow.deleteProject') }}</UButton>
        <UButton color="neutral" variant="ghost" @click="deleting = false">{{ $t('common.cancel') }}</UButton>
      </template>
    </UModal>
  </AppGate>
</template>
