<script setup lang="ts">
import type { DropdownMenuItem } from '@nuxt/ui'
import type { FlowTask, Person } from '~/utils/types'

// The open task (design "Flow"): everything about it can be changed in place; each choice is saved at once.
// My Day and the date are two separate things: one never changes the other.
const props = defineProps<{ task: FlowTask }>()
const emit = defineEmits<{ toggle: []; remove: []; close: []; statuses: [] }>()
const { t } = useI18n()
const { say } = useWords()
const flow = useFlow()
const toast = useToast()
const text = useFlowText()
const title = ref('')
const wording = useWording(() => props.task, 'title', title)
// What the person is typing is saved when the field is left, the task is closed or another one is opened.
let editing: FlowTask | null = null
function commit() {
  if (!editing || !wording.touched) return
  const name = title.value.replace(/\s+/g, ' ').trim()
  if (!name || name === editing.title) return wording.fill(wording.source)
  wording.sent(name)
  flow.patchTask(editing.id, { title: name })
}
watch(() => props.task, (now, before) => {
  if (before && before.id !== now.id) commit()
  if (now.id !== before?.id) wording.fill()
  editing = now
}, { immediate: true })
onBeforeUnmount(commit)

const today = flow.today
// Dated today, it is in My Day by its date: there is nothing to choose, and a click says why.
const byDate = computed(() => myDate(props.task) === today.value)
const pinned = computed(() => byDate.value || props.task.day_on === today.value)
function day() {
  if (byDate.value) return toast.add({ title: t('flow.dayByDate'), icon: 'i-lucide-calendar', duration: 5000 })
  flow.patchTask(props.task.id, { day_on: pinned.value ? null : today.value })
}
const dates = computed(() => {
  const wd = new Date(`${today.value}T12:00`).getDay()
  const list = [
    { on: today.value, label: text.day(today.value) },
    { on: addDays(today.value, 1), label: text.day(addDays(today.value, 1)) },
    { on: addDays(today.value, (5 - wd + 7) % 7), label: '' },
    { on: addDays(today.value, (8 - wd) % 7 || 7), label: t('flow.nextMonday') },
  ]
  list[2]!.label = text.weekday(list[2]!.on)
  return list.filter((d, i) => list.findIndex((x) => x.on === d.on) === i)
})
// Date, priority, project and sprint: one line each, with what is chosen; the choices open in a menu.
const picking = ref(false)
const dateField = useTemplateRef<{ inputRef: HTMLInputElement }>('dateField')
watch(() => props.task.id, () => (picking.value = false))
const choice = (label: string, checked: boolean, onSelect: () => void): DropdownMenuItem => ({ label, type: 'checkbox', checked, onSelect })
const setDate = (on: string | null) => { picking.value = false; flow.patchTask(props.task.id, { scheduled_on: on }) }
const known = computed(() => !props.task.scheduled_on || dates.value.some((d) => d.on === props.task.scheduled_on))
const dateItems = computed<DropdownMenuItem[][]>(() => [
  dates.value.map((d) => choice(d.label, props.task.scheduled_on === d.on, () => setDate(d.on))),
  [choice(t('flow.otherDate'), !known.value, () => { picking.value = true; setTimeout(() => dateField.value?.inputRef?.focus(), 200) }), choice(t('flow.noDate'), !props.task.scheduled_on, () => setDate(null))],
])
const priorityItems = computed<DropdownMenuItem[]>(() => [0, 1, 2].map((p) => choice(t(`flow.priority.${p}`), props.task.priority === p, () => flow.patchTask(props.task.id, { priority: p }))))
const project = computed(() => flow.projects.value.find((p) => p.id === props.task.project) ?? null)
const projectItems = computed<DropdownMenuItem[][]>(() => [
  flow.projects.value.filter((p) => p.access === 'full' && !p.archived).map((p) => choice(say(p, 'name'), props.task.project === p.id, () => flow.patchTask(props.task.id, { project: p.id }))),
  [choice(t('flow.none'), !project.value, () => flow.patchTask(props.task.id, { project: null }))],
])
// Members of its project choose who does it, among themselves; only the person who wrote it can show it to others.
const mayGive = computed(() => props.task.mine || project.value?.access === 'full')
onMounted(flow.loadPeople)
// The people who can be chosen, and those it is given to even when they no longer could.
const people = computed(() => {
  const base = props.task.mine ? flow.people.value : [...(props.task.owner ? [props.task.owner] : []), ...(project.value?.members ?? [])]
  return [...new Map([...base, ...props.task.assignees].map((p) => [p.id, p])).values()]
})
const given = (p: Person) => props.task.assignees.some((x) => x.id === p.id)
const give = (p: Person) => flow.patchTask(props.task.id, { assignees: given(p) ? props.task.assignees.filter((x) => x.id !== p.id) : [...props.task.assignees, p] })
// Sprints this person manages, for whoever does the task. In one managed by someone else, it stays there.
const inSprint = computed(() => flow.openSprints.value.find((s) => s.id === props.task.sprint) ?? null)
const fixed = computed(() => props.task.in_other_sprint || (!!inSprint.value && !inSprint.value.manage))
const sprintChoices = computed(() => (fixed.value ? [] : flow.openSprints.value.filter((s) => s.manage && doneBy(props.task, s.person))))
const sprintName = (s: (typeof sprintChoices.value)[number]) => text.sprint(s) + (s.state === 'draft' ? ` · ${t('flow.sprint.draft')}` : '')
const sprintItems = computed<DropdownMenuItem[][]>(() => [
  sprintChoices.value.map((s) => choice(sprintName(s), props.task.sprint === s.id, () => flow.patchTask(props.task.id, { sprint: s.id }))),
  [choice(t('flow.none'), !inSprint.value, () => flow.patchTask(props.task.id, { sprint: null }))],
])
// In an archived project: no My Day and no sprint until it is back.
const resting = computed(() => flow.rests(props.task))
// Someone else's task, taken out of this person's project: theirs again.
function takeOut() {
  commit()
  flow.patchTask(props.task.id, { project: null })
  emit('close')
}
const pill = (on: boolean) => ['flow-pill', on ? 'bg-(--ui-primary) text-(--ui-text-inverted)' : 'bg-(--ui-bg-elevated) text-(--ui-text) hover:bg-(--ui-bg-accented)']
</script>

<template>
  <div class="flex flex-col gap-4">
    <div>
      <UTextarea v-model="title" :rows="1" autoresize :maxrows="6" maxlength="300" class="w-full" variant="none" :aria-label="$t('flow.taskTitle')" :dir="title ? 'auto' : undefined" :ui="{ base: 'px-0 font-title text-xl font-semibold text-(--ui-text-highlighted) focus-visible:ring-2 focus-visible:ring-(--app-accent) rounded-lg' }" @change="commit" @keydown.enter.prevent="($event.target as HTMLElement).blur()" />
      <Translation app="flow" kind="task" :row="task" field="title" can-edit :edit="wording" />
    </div>
    <p v-if="!task.mine && task.owner" class="-mt-2 flex items-center gap-2 text-[14px] text-(--ui-text-muted)"><CollabAvatar :person="task.owner" size="xs" aria-hidden="true" /><bdi>{{ $t('flow.from', { name: task.owner.name }) }}</bdi></p>
    <div class="-mt-2 flex flex-wrap items-center gap-2">
      <FlowStatusMenu :task="task" @edit="emit('statuses')" />
      <UTooltip v-if="!resting" :text="byDate ? $t('flow.dayByDate') : $t('flow.dateKept')">
        <button type="button" class="flex min-h-9 items-center gap-2 rounded-full px-3.5 text-[14px] font-medium transition-colors pointer-coarse:min-h-11" :class="pinned ? 'bg-(--cloudy-flow-sun-tint) text-(--cloudy-flow-sun-text)' : 'bg-(--ui-bg-elevated) text-(--ui-text) hover:bg-(--ui-bg-accented)'" :aria-pressed="pinned" @click="day"><UIcon name="i-lucide-sun" class="size-[18px] shrink-0" :class="pinned ? 'text-(--cloudy-flow-sun)' : 'text-(--ui-text-dimmed)'" />{{ $t('flow.nav.day') }}</button>
      </UTooltip>
    </div>

    <div class="rounded-2xl border border-(--ui-border) p-1">
      <FlowPickMenu :label="$t('flow.date')" icon="i-lucide-calendar" :value="task.scheduled_on ? text.day(task.scheduled_on) : $t('flow.noDate')" :items="dateItems" />
      <div v-if="picking" class="px-2.5 pb-2"><UInput ref="dateField" type="date" size="lg" :model-value="task.scheduled_on || ''" class="w-full" :aria-label="$t('flow.otherDate')" @change="(e: Event) => flow.patchTask(task.id, { scheduled_on: (e.target as HTMLInputElement).value || null })" @keydown.enter.prevent="picking = false" /></div>
      <FlowPickMenu :label="$t('flow.priorityLabel')" icon="i-lucide-flag" :value="$t(`flow.priority.${task.priority}`)" :items="priorityItems" />
      <FlowPickMenu v-if="task.mine || project" :label="$t('flow.project')" icon="i-lucide-layout-grid" :value="project ? say(project, 'name') : $t('flow.none')" :items="task.mine ? projectItems : undefined" />
      <FlowPickMenu v-if="!resting && (sprintChoices.length || fixed)" :label="$t('flow.sprintLabel')" icon="i-cloudy-track" :value="inSprint ? (fixed ? text.sprintOf(inSprint) : sprintName(inSprint)) : fixed ? $t('flow.inOtherSprint') : $t('flow.none')" :items="fixed ? undefined : sprintItems" />
    </div>
    <div v-if="mayGive && people.length > 1" role="group" aria-labelledby="flow-who" aria-describedby="flow-who-hint">
      <h3 id="flow-who" class="flow-label">{{ $t('flow.assignedTo') }}</h3>
      <div class="flex flex-wrap gap-1.5">
        <button v-for="p in people" :key="p.id" type="button" class="ps-1.5!" :class="pill(given(p))" :aria-pressed="given(p)" @click="give(p)"><CollabAvatar :person="p" size="xs" aria-hidden="true" /><bdi>{{ p.me ? $t('flow.me') : shortName(p, people) }}</bdi><UIcon v-if="given(p)" name="i-lucide-check" class="size-3.5" /></button>
      </div>
      <p id="flow-who-hint" class="mt-2 text-[13px] text-(--ui-text-muted)">{{ task.mine ? $t('flow.assignHint') : $t('flow.assignHintOf', { name: task.owner?.name || task.owner?.initials || '?' }) }}</p>
    </div>
    <div v-else-if="!mayGive && task.assignees.length > 1" role="group" aria-labelledby="flow-who">
      <h3 id="flow-who" class="flow-label">{{ $t('flow.assignedTo') }}</h3>
      <ul class="flex flex-wrap gap-x-4 gap-y-2 text-[14.5px] text-(--ui-text)"><li v-for="p in task.assignees" :key="p.id" class="flex items-center gap-2"><CollabAvatar :person="p" size="xs" aria-hidden="true" /><bdi>{{ p.me ? $t('flow.me') : p.name || p.initials }}</bdi></li></ul>
    </div>
    <div v-if="!task.mine && project?.mine">
      <UButton color="neutral" variant="outline" size="sm" icon="i-lucide-folder-minus" aria-describedby="flow-out-hint" @click="takeOut">{{ $t('flow.takeOut') }}</UButton>
      <p id="flow-out-hint" class="mt-2 text-[13px] text-(--ui-text-muted)">{{ $t('flow.takeOutHint', { name: task.owner?.name || task.owner?.initials || '?' }) }}</p>
    </div>
    <!-- Notes written before the conversation existed: kept, and still read here. -->
    <div v-if="task.note" role="group" aria-labelledby="flow-note">
      <h3 id="flow-note" class="flow-label mb-1!">{{ $t('flow.note') }}</h3>
      <p class="max-h-40 overflow-y-auto whitespace-pre-wrap text-[14.5px] text-(--ui-text) [overflow-wrap:anywhere]" dir="auto" tabindex="0">{{ say(task, 'note') }}</p>
      <Translation app="flow" kind="task" :row="task" field="note" :can-edit="task.mine" class="mt-1" />
    </div>

    <div class="flex gap-2">
      <UButton class="flex-1 justify-center" size="lg" color="neutral" :variant="task.done_at ? 'outline' : 'solid'" :icon="task.done_at ? 'i-lucide-rotate-ccw' : 'i-lucide-check'" @click="commit(); emit('toggle')">{{ task.done_at ? $t('flow.reopen') : $t('flow.markDone') }}</UButton>
      <UButton v-if="task.mine" size="lg" color="error" variant="soft" icon="i-lucide-trash-2" :aria-label="$t('flow.deleteTask')" @click="emit('remove')" />
    </div>
    <FlowActivity :task="task" />
  </div>
</template>

<style scoped>
.flow-pill { display: inline-flex; min-height: 36px; align-items: center; gap: 7px; border-radius: 999px; padding: 0 14px; font-size: 14px; font-weight: 500; transition: background-color 0.15s; }
:deep(.flow-label), .flow-label { margin-bottom: 8px; font-size: 13px; font-weight: 600; color: var(--ui-text-muted); }
</style>
