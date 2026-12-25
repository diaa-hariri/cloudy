<script setup lang="ts">
import type { FlowTask } from '~/utils/types'

// Every task (design "Flow"): what is to do, then what is completed, in a section that folds. Four filters, three
// orders, and the top bar's search apply to both.
const props = defineProps<{ query: string; selected?: string | null }>()
const emit = defineEmits<{ toggle: [FlowTask]; open: [FlowTask]; day: [FlowTask]; count: [{ open: number; done: number }]; clear: [] }>()
const { t, locale } = useI18n()
const { say } = useWords()
const flow = useFlow()
const text = useFlowText()
const api = useApi()
const toast = useToast()
const errorText = useErrorText()
const { today } = flow
const project = ref('all')
const priority = ref('all')
const date = ref('all')
const status = ref('all')
const state = ref('all')
const sort = ref<'date' | 'priority' | 'project'>('date')
const options = {
  project: computed(() => [{ value: 'all', label: t('flow.filter.allProjects') }, ...flow.projects.value.filter((p) => !p.archived).map((p) => ({ value: p.id, label: say(p, 'name') })), { value: 'none', label: t('flow.noProject') }]),
  priority: computed(() => [{ value: 'all', label: t('flow.filter.allPriorities') }, ...[2, 1, 0].map((p) => ({ value: String(p), label: t(`flow.priority.${p}`) }))]),
  date: computed(() => ['all', 'today', 'week', 'none'].map((value) => ({ value, label: t(`flow.filter.date.${value}`) }))),
  status: computed(() => [{ value: 'all', label: t('flow.filter.allStatuses') }, ...flow.statuses.value.map((s) => ({ value: s.id, label: text.status(s.id) }))]),
  state: computed(() => ['all', 'late', ...(flow.openSprints.value.length ? ['sprint'] : []), 'nosprint'].map((value) => ({ value, label: t(`flow.filter.state.${value}`) }))),
  sort: computed(() => ['date', 'priority', 'project'].map((value) => ({ value, label: t(`flow.filter.sort.${value}`) }))),
}
const filtered = computed(() => [project, priority, date, status, state].some((f) => f.value !== 'all') || !!props.query)
function clear() {
  for (const f of [project, priority, date, status, state]) f.value = 'all'
  if (props.query) emit('clear')
}
const fold = (s: string) => s.normalize('NFKD').replace(/[\u0300-\u036f\u064b-\u0652]/g, '').replace(/[أإآ]/g, 'ا').toLocaleLowerCase(locale.value)
const openSprints = computed(() => new Set(flow.openSprints.value.map((s) => s.id)))
const matching = computed(() => {
  const day = today.value
  const week = addDays(day, 6)
  const words = fold(props.query.trim()).split(/\s+/).filter(Boolean)
  return (x: FlowTask) => {
    if (project.value !== 'all' && (x.project ?? 'none') !== project.value) return false
    if (priority.value !== 'all' && x.priority !== +priority.value) return false
    if (status.value !== 'all' && x.status !== status.value) return false
    if (date.value === 'today' ? !(x.scheduled_on && x.scheduled_on <= day) : date.value === 'week' ? !(x.scheduled_on && x.scheduled_on <= week) : date.value === 'none' && x.scheduled_on) return false
    if (state.value === 'late' ? x.done_at || !(x.scheduled_on && x.scheduled_on < day) : state.value === 'sprint' ? !openSprints.value.has(x.sprint!) : state.value === 'nosprint' && (x.in_other_sprint || openSprints.value.has(x.sprint!))) return false
    if (!words.length) return true
    const hay = fold(`${everyWording(x, 'title', 'note')} ${everyWording((x.project && flow.projectMap.value.get(x.project)) || {}, 'name')}`)
    return words.every((w) => hay.includes(w))
  }
})
const found = computed(() => flow.tasks.value.filter((x) => !x.done_at && matching.value(x)).sort(byDate))
// Tasks completed longer ago than what the store keeps are read page by page, when asked for.
const older = shallowRef<FlowTask[]>([])
const next = ref<string | null>(null)
const complete = ref(false)
const busy = ref(false)
const doneOpen = ref(localStorage.getItem('flow-all-done') !== 'closed')
watch(doneOpen, (v) => localStorage.setItem('flow-all-done', v ? 'open' : 'closed'))
const done = computed(() => [...flow.tasks.value.filter((x) => x.done_at), ...older.value.filter((x) => !flow.taskMap.value.has(x.id) && !flow.rests(x))]
  .filter((x) => matching.value(x)).sort((a, b) => b.done_at!.localeCompare(a.done_at!)))
async function more() {
  busy.value = true
  try {
    // The first pages can hold only what is known already: read on until something new comes.
    for (let fresh = 0; !fresh && !complete.value;) {
      const res = await api.post<{ tasks: FlowTask[]; next: string | null }>('/flow/tasks/search', { state: 'done', limit: 50, ...(next.value ? { after: next.value } : {}) })
      const known = new Set(older.value.map((x) => x.id))
      const rows = res.tasks.filter((x) => !known.has(x.id))
      fresh = rows.filter((x) => !flow.taskMap.value.has(x.id)).length
      older.value = [...older.value, ...rows]
      next.value = res.next
      complete.value = !res.next
    }
  } catch (e) {
    toast.add({ title: errorText(e), color: 'error' })
  } finally {
    busy.value = false
  }
}
watch([() => found.value.length, () => done.value.length], ([open, finished]) => emit('count', { open, done: finished }), { immediate: true })
const groups = computed(() => {
  const day = today.value
  const out = new Map<string, { label: string; late?: boolean; tasks: FlowTask[] }>()
  const put = (key: string, label: string, x: FlowTask, late = false) => {
    if (!out.has(key)) out.set(key, { label, late, tasks: [] })
    out.get(key)!.tasks.push(x)
  }
  if (sort.value === 'priority') {
    for (const p of [2, 1, 0]) for (const x of found.value) if (x.priority === p) put(String(p), t(`flow.priority.${p}`), x)
  } else if (sort.value === 'project') {
    for (const p of flow.projects.value) for (const x of found.value) if (x.project === p.id) put(p.id, say(p, 'name'), x)
    for (const x of found.value) if (!x.project || !flow.projectMap.value.get(x.project) || flow.projectMap.value.get(x.project)!.deleted) put('none', t('flow.noProject'), x)
  } else {
    for (const x of found.value) {
      const n = x.scheduled_on ? daysBetween(day, x.scheduled_on) : null
      const key = n === null ? 'none' : n < 0 ? 'late' : n === 0 ? 'today' : n === 1 ? 'tomorrow' : n < 7 ? 'week' : 'later'
      put(key, t(`flow.group.${key}`), x, key === 'late')
    }
  }
  return [...out.entries()].map(([key, g]) => ({ key, ...g }))
})
const any = computed(() => flow.tasks.value.some((x) => !x.deleted))
const examples = computed(() => [t('flow.example1'), t('flow.example2'), t('flow.example3')])
</script>

<template>
  <div class="flex flex-col gap-5">
    <div v-if="any" class="flex flex-wrap items-center gap-2">
      <USelect v-model="project" :items="options.project.value" class="flow-filter" :class="project === 'all' ? '' : 'is-on'" :aria-label="$t('flow.project')" />
      <USelect v-model="priority" :items="options.priority.value" class="flow-filter" :class="priority === 'all' ? '' : 'is-on'" :aria-label="$t('flow.priorityLabel')" />
      <USelect v-model="date" :items="options.date.value" class="flow-filter" :class="date === 'all' ? '' : 'is-on'" :aria-label="$t('flow.date')" />
      <USelect v-model="status" :items="options.status.value" class="flow-filter" :class="status === 'all' ? '' : 'is-on'" :aria-label="$t('flow.statusLabel')" />
      <USelect v-model="state" :items="options.state.value" class="flow-filter" :class="state === 'all' ? '' : 'is-on'" :aria-label="$t('flow.filter.stateLabel')" />
      <USelect v-model="sort" :items="options.sort.value" icon="i-lucide-arrow-up-down" variant="ghost" class="flow-filter ms-auto" :aria-label="$t('flow.filter.sortLabel')" />
    </div>
    <p v-if="query" class="flex flex-wrap items-center gap-2 text-[15px] text-(--ui-text)">{{ $t('flow.searchFor', { q: query }) }}<UButton size="sm" color="neutral" variant="soft" icon="i-lucide-x" @click="emit('clear')">{{ $t('flow.clearSearch') }}</UButton></p>

    <section v-for="g in groups" :key="g.key" :aria-labelledby="`flow-g-${g.key}`">
      <h2 :id="`flow-g-${g.key}`" class="mb-2 px-1 text-[13px] font-semibold" :class="g.late ? 'text-(--fg-err)' : 'text-(--ui-text-muted)'"><bdi>{{ g.label }}</bdi> · {{ g.tasks.length }}</h2>
      <FlowList :tasks="g.tasks" :label="g.label" :selected="selected" :hide-project="sort === 'project'" @toggle="(x) => emit('toggle', x)" @open="(x) => emit('open', x)" @day="(x) => emit('day', x)" />
    </section>

    <div v-if="any && !groups.length && !done.length" class="flex flex-col items-center gap-3 py-12 text-center">
      <UIcon name="i-lucide-list-filter" class="size-10 text-(--ui-text-dimmed)" />
      <h2 class="font-title text-xl font-semibold text-(--ui-text-highlighted)">{{ $t('flow.nothingFound') }}</h2>
      <UButton v-if="filtered" color="neutral" variant="outline" @click="clear">{{ $t('flow.clearFilters') }}</UButton>
    </div>
    <AppEmptyState v-else-if="!any" app="flow" :title="$t('flow.allEmptyTitle')" :body="$t('flow.allEmptyBody')">
      <ul class="flex flex-col items-center gap-2">
        <li v-for="e in examples" :key="e" class="rounded-full bg-(--ui-bg-elevated) px-4 py-2 text-[14px] text-(--ui-text)">{{ e }}</li>
      </ul>
    </AppEmptyState>

    <section v-if="done.length" aria-labelledby="flow-all-done">
      <h2 id="flow-all-done" class="px-1"><button type="button" class="flex min-h-11 items-center gap-1.5 text-[13px] font-semibold text-(--ui-text-muted)" :aria-expanded="doneOpen" @click="doneOpen = !doneOpen">{{ $t('flow.completedCount', { count: done.length }, done.length) }}<UIcon name="i-lucide-chevron-down" class="size-4 transition-transform" :class="doneOpen ? '' : '-rotate-90 rtl:rotate-90'" /></button></h2>
      <template v-if="doneOpen">
        <FlowList :tasks="done" :label="$t('flow.nav.done')" :selected="selected" @toggle="(x) => emit('toggle', x)" @open="(x) => emit('open', x)" @day="(x) => emit('day', x)" />
        <UButton v-if="!complete" class="mx-auto mt-3 flex" color="neutral" variant="outline" :loading="busy" @click="more">{{ $t('flow.more') }}</UButton>
      </template>
    </section>

    <div class="flex flex-wrap gap-2">
      <UButton to="/flow?view=done" color="neutral" variant="ghost" icon="i-lucide-circle-check">{{ $t('flow.nav.done') }}</UButton>
      <UButton to="/flow?view=deleted" color="neutral" variant="ghost" icon="i-lucide-trash-2">{{ $t('flow.nav.deleted') }}</UButton>
    </div>
  </div>
</template>

<style scoped>
.flow-filter { min-height: 38px; max-width: 200px; border-radius: 999px; }
.flow-filter.is-on { background: var(--app-tint); color: var(--app-on-tint); }
</style>
