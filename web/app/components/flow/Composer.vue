<script setup lang="ts">
import { parseFlow } from '~/utils/quickentry'
import type { FlowPart } from '~/utils/quickentry'
import type { Person } from '~/utils/types'

// The entry field (design "Flow"): a sentence, understood on this device only. What was recognised appears as chips;
// removing one puts its words back in the title. A doubtful date or an unknown project is only proposed. The title
// alone is enough: a task joins My Day only when that is chosen here, or when it is dated today.
const props = defineProps<{ project?: string | null; day?: boolean }>()
const emit = defineEmits<{ added: [string] }>()
const { t, locale } = useI18n()
const { say, isTranslated } = useWords()
const flow = useFlow()
const toast = useToast()
const text = useFlowText()
const input = ref('')
const ignore = ref<FlowPart[]>([])
const picked = ref<string | null>(null)
const create = ref(false)
const toDay = ref(false)
const given = shallowRef<Person[]>([])
const shake = ref(false)
const field = ref<{ inputRef?: HTMLInputElement } | null>(null)
defineExpose({ focus: () => field.value?.inputRef?.focus() })
watch(input, (v) => {
  if (v.trim()) return flow.loadPeople()
  ignore.value = []
  picked.value = null
  create.value = toDay.value = false
  given.value = []
})
const isGiven = (p: Person) => given.value.some((x) => x.id === p.id)
const choices = computed(() => flow.people.value.map((p) => ({
  label: p.me ? t('flow.me') : p.name,
  type: 'checkbox' as const,
  checked: isGiven(p),
  onUpdateChecked: (on: boolean) => { given.value = on ? [...given.value, p] : given.value.filter((x) => x.id !== p.id) },
  onSelect: (e: Event) => e.preventDefault(), // several can be chosen before it closes
})))
const open = computed(() => flow.projects.value.filter((p) => !p.archived && p.access === 'full'))
// "#home" finds a project by its own name and by the one shown here.
const byAnyName = computed(() => open.value.flatMap((p) => (isTranslated(p, 'name') ? [p, { ...p, name: say(p, 'name') }] : [p])))
const draft = computed(() =>
  input.value.trim() ? parseFlow(input.value, { now: new Date(`${flow.today.value}T12:00`), lang: locale.value, projects: byAnyName.value, ignore: ignore.value }) : null,
)
const date = computed(() => picked.value ?? draft.value?.date ?? null)
const project = computed(() => {
  const id = draft.value?.project ?? (create.value ? null : props.project)
  return id ? (flow.projectMap.value.get(id) ?? null) : null
})
const placeholder = computed(() => {
  const p = props.project ? flow.projectMap.value.get(props.project) : null
  return p ? t('flow.addToProject', { name: say(p, 'name') }) : t('flow.addTask')
})
function drop(part: FlowPart) {
  if (part === 'date') picked.value = null
  ignore.value = [...new Set([...ignore.value, part])]
  field.value?.inputRef?.focus()
}
function submit() {
  const d = draft.value
  if (!d?.title) {
    shake.value = true
    setTimeout(() => (shake.value = false), 400)
    return
  }
  let title = d.title
  let to = project.value?.id ?? null
  if (create.value && d.maybeProject) {
    to = flow.addProject(d.maybeProject, FLOW_COLORS[flow.projects.value.length % FLOW_COLORS.length]!).id
    title = title.replace(`#${d.maybeProject}`, '').replace(/\s+/g, ' ').trim() || d.maybeProject
  }
  const on = date.value
  const row = flow.addTask({ title, project: to, scheduled_on: on, priority: d.priority, day_on: toDay.value ? flow.today.value : null, assignees: given.value })
  // Said where it went when the list on screen does not show it.
  const place = on ? text.day(on) : toDay.value ? t('flow.nav.day') : t('flow.noDate')
  const hidden = props.day && !toDay.value && on !== flow.today.value
  input.value = ''
  emit('added', row.id)
  toast.add({
    title: t('flow.added'),
    description: hidden ? t('flow.addedElsewhere', { date: place }) : place,
    icon: 'i-lucide-circle-check',
    duration: 5000,
    actions: [{ label: t('common.undo'), onClick: () => flow.setDeleted(row.id, true) }],
  })
}
</script>

<template>
  <form class="sticky bottom-0 z-20 -mx-1 flex flex-col gap-2 bg-linear-to-t from-(--cloudy-canvas) from-75% to-transparent px-1 pb-4 pt-5 max-sm:bottom-[calc(68px+env(safe-area-inset-bottom))]" @submit.prevent="submit">
    <div v-if="draft" class="flex flex-wrap items-center gap-1.5" aria-live="polite">
      <button v-if="project" type="button" class="flow-chip bg-(--ui-bg-elevated) text-(--ui-text)" :disabled="!draft.project" :aria-label="$t('flow.removePart', { part: say(project, 'name') })" @click="drop('project')">
        <span class="size-2 rounded-[3px]" :style="{ background: flowColor(project.color) }" aria-hidden="true" />{{ say(project, 'name') }}<UIcon v-if="draft.project" name="i-lucide-x" class="size-3.5" />
      </button>
      <button v-if="date" type="button" class="flow-chip bg-(--app-tint) text-(--app-on-tint)" :aria-label="$t('flow.removePart', { part: text.day(date) })" @click="drop('date')">{{ text.day(date) }}<UIcon name="i-lucide-x" class="size-3.5" /></button>
      <button v-if="draft.priority" type="button" class="flow-chip" :class="draft.priority === 2 ? 'bg-(--tint-err) text-(--fg-err)' : 'bg-(--cloudy-flow-sun-tint) text-(--cloudy-flow-sun-text)'" :aria-label="$t('flow.removePart', { part: $t(`flow.priority.${draft.priority}`) })" @click="drop('priority')">{{ $t(`flow.priority.${draft.priority}`) }}<UIcon name="i-lucide-x" class="size-3.5" /></button>
      <button v-if="draft.maybeDate && !date && !ignore.includes('date')" type="button" class="flow-chip border border-dashed border-(--ui-border-accented) text-(--ui-text-muted)" @click="picked = draft.maybeDate"><UIcon name="i-lucide-plus" class="size-3.5" />{{ $t('flow.maybeDate', { date: text.day(draft.maybeDate) }) }}</button>
      <button v-if="draft.maybeProject" type="button" class="flow-chip border border-dashed" :class="create ? 'border-(--app-accent) bg-(--app-tint) text-(--app-on-tint)' : 'border-(--ui-border-accented) text-(--ui-text-muted)'" :aria-pressed="create" @click="create = !create"><UIcon :name="create ? 'i-lucide-check' : 'i-lucide-plus'" class="size-3.5" />{{ $t('flow.createProjectNamed', { name: draft.maybeProject }) }}</button>
      <button v-if="date !== flow.today.value" type="button" class="flow-chip border" :class="toDay ? 'border-(--cloudy-flow-sun) bg-(--cloudy-flow-sun-tint) text-(--cloudy-flow-sun-text)' : 'border-dashed border-(--ui-border-accented) text-(--ui-text-muted)'" :aria-pressed="toDay" @click="toDay = !toDay"><UIcon name="i-lucide-sun" class="size-3.5" />{{ $t('flow.nav.day') }}</button>
      <UDropdownMenu v-if="flow.others.value.length" :items="choices">
        <button type="button" class="flow-chip border" :class="given.length ? 'border-(--app-accent) bg-(--app-tint) text-(--app-on-tint)' : 'border-dashed border-(--ui-border-accented) text-(--ui-text-muted)'"><FlowPeople v-if="given.length" :people="given" class="-ms-1.5" /><UIcon v-else name="i-lucide-user-plus" class="size-3.5" /><bdi v-if="given.length < 2" :aria-hidden="!!given.length">{{ !given[0] ? $t('flow.assign') : given[0].me ? $t('flow.me') : given[0].name.split(' ')[0] }}</bdi></button>
      </UDropdownMenu>
    </div>
    <div class="flex items-center gap-2">
      <UInput ref="field" v-model="input" size="xl" class="min-w-0 flex-1" :class="shake ? 'mi-shake' : ''" :placeholder="placeholder" :aria-label="placeholder" maxlength="300" autocomplete="off" enterkeyhint="done" :dir="input ? 'auto' : undefined" :ui="{ base: 'h-13 rounded-[18px] bg-(--ui-bg) shadow-[0_8px_24px_var(--cloudy-shadow)]' }" />
      <UButton type="submit" icon="i-lucide-arrow-up" color="neutral" size="xl" class="size-13 shrink-0 justify-center rounded-full" :aria-label="$t('flow.add')" :disabled="!input.trim()" />
    </div>
  </form>
</template>

<style scoped>
.flow-chip { display: inline-flex; min-height: 32px; align-items: center; gap: 6px; border-radius: 999px; padding: 0 12px; font-size: 13px; font-weight: 500; }
</style>
