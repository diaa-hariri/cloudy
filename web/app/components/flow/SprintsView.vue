<script setup lang="ts">
import type { FlowSprint, FlowTask } from '~/utils/types'

// Sprints (design "Flow"): a running one with its chart and tasks, those being prepared, and what the past ones
// achieved. When several run, for oneself or for the family, a line of choices above the chart says which is shown.
const props = defineProps<{ running: FlowSprint[]; active: FlowSprint | null; selected?: string | null }>()
const emit = defineEmits<{ toggle: [FlowTask]; open: [FlowTask]; day: [FlowTask]; plan: [FlowSprint | null]; add: [] }>()
const { t } = useI18n()
const flow = useFlow()
const text = useFlowText()
const { say } = useWords()
const segment = ref<'open' | 'done'>('open')
const mine = computed(() => (props.active ? flow.tasks.value.filter((x) => x.sprint === props.active!.id).sort(byDate) : []))
const lists = computed(() => ({ open: mine.value.filter((x) => !x.done_at), done: mine.value.filter((x) => x.done_at) }))
const groups = computed(() => {
  const out = new Map<string, { name: string; color: string | null; tasks: FlowTask[] }>()
  for (const x of lists.value[segment.value]) {
    const p = x.project ? flow.projectMap.value.get(x.project) : null
    const key = p && !p.deleted ? p.id : 'none'
    if (!out.has(key)) out.set(key, { name: key === 'none' ? t('flow.noProject') : say(p!, 'name'), color: key === 'none' ? null : p!.color, tasks: [] })
    out.get(key)!.tasks.push(x)
  }
  return [...out.entries()]
})
// Projects are only named when there is one: a sprint someone else prepared shows none.
const named = computed(() => groups.value.some(([key]) => key !== 'none'))
const drafts = computed(() => flow.openSprints.value.filter((s) => s.state === 'draft'))
const count = (s: FlowSprint) => flow.tasks.value.filter((x) => x.sprint === s.id && !x.done_at).length
const past = computed(() => flow.sprints.value.filter((s) => s.state === 'ended').sort((a, b) => (b.closed_at ?? '').localeCompare(a.closed_at ?? '')))
const pct = (s: FlowSprint) => (s.total ? Math.round((s.done! / s.total) * 100) : 0)

const ending = ref(false)
const busy = ref(false)
async function end() {
  busy.value = true
  const id = props.active!.id
  await flow.retry() // what is still on its way counts
  const res = await flow.sprint.end(id)
  busy.value = false
  ending.value = false
  if (res) navigateTo(`/flow?view=sprints&result=${id}`)
}
</script>

<template>
  <div class="flex flex-col gap-6" :class="running.length || drafts.length ? 'max-w-3xl' : ''">
    <div v-if="running.length > 1" class="flex flex-wrap gap-2" role="group" :aria-label="$t('flow.sprint.currentAll')">
      <NuxtLink v-for="s in running" :key="s.id" :to="`/flow?view=sprints&sprint=${s.id}`" replace class="flex min-h-11 max-w-full items-center gap-2 rounded-full border px-4 text-[14.5px] font-medium" :class="active?.id === s.id ? 'border-(--ui-text) bg-(--ui-bg) text-(--ui-text-highlighted)' : 'border-(--ui-border) text-(--ui-text-muted) hover:bg-(--ui-bg)'" :aria-current="active?.id === s.id ? 'true' : undefined"><CollabAvatar v-if="s.person || s.by" :person="s.person || s.by" size="xs" class="-ms-1.5" aria-hidden="true" /><span class="truncate"><bdi>{{ text.sprintOf(s) }}</bdi></span></NuxtLink>
    </div>
    <section v-if="active" class="flex flex-col gap-5 rounded-[22px] border border-(--ui-border) bg-(--ui-bg) p-5" :aria-label="$t('flow.sprint.current')">
      <span class="self-start rounded-full bg-(--app-tint) px-3 py-1 text-[12.5px] font-semibold text-(--app-on-tint)">{{ $t('flow.sprint.current') }}</span>
      <FlowSprintSummary :sprint="active" />
      <div v-if="active.manage" class="grid grid-cols-2 gap-2">
        <UButton size="lg" color="neutral" variant="outline" icon="i-lucide-plus" class="justify-center" @click="emit('add')">{{ $t('flow.sprint.addTasks') }}</UButton>
        <UButton size="lg" color="neutral" variant="outline" icon="i-lucide-square" class="justify-center" @click="ending = true">{{ $t('flow.sprint.end') }}</UButton>
      </div>
    </section>
    <AppEmptyState v-else-if="!drafts.length" app="flow" :title="$t('flow.sprint.emptyTitle')" :body="$t('flow.sprint.emptyBody')">
      <UButton size="lg" color="neutral" icon="i-lucide-plus" @click="emit('plan', null)">{{ $t('flow.sprint.new') }}</UButton>
    </AppEmptyState>

    <template v-if="active">
      <div class="grid grid-cols-2 gap-1 rounded-2xl bg-(--ui-bg-elevated) p-1" role="group" :aria-label="text.sprint(active)">
        <button v-for="s in (['open', 'done'] as const)" :key="s" type="button" class="min-h-11 rounded-xl text-[15px] font-medium" :class="segment === s ? 'bg-(--ui-bg) text-(--ui-text-highlighted) shadow-sm' : 'text-(--ui-text-muted)'" :aria-pressed="segment === s" @click="segment = s">{{ s === 'open' ? $t('flow.toDoTitle') : $t('flow.doneTitle') }} · {{ lists[s].length }}</button>
      </div>
      <section v-for="[key, g] in groups" :key="key" :aria-label="g.name">
        <h2 v-if="named" :id="`flow-s-${key}`" class="mb-2 flex items-center gap-2 px-1 text-[13px] font-semibold text-(--ui-text-muted)"><span class="size-2 rounded-[3px]" :style="{ background: flowColor(g.color) }" aria-hidden="true" /><bdi>{{ g.name }}</bdi></h2>
        <FlowList :tasks="g.tasks" :label="g.name" hide-project hide-sprint :selected="selected" @toggle="(x) => emit('toggle', x)" @open="(x) => emit('open', x)" @day="(x) => emit('day', x)" />
      </section>
      <p v-if="!groups.length" class="py-4 text-center text-(--ui-text-muted)">{{ segment === 'open' ? $t('flow.sprint.nothingOpen') : $t('flow.sprint.nothingDone') }}</p>
    </template>

    <section v-for="s in drafts" :key="s.id" class="flex flex-wrap items-center gap-4 rounded-[22px] border border-dashed border-(--ui-border-accented) p-5" :aria-labelledby="`flow-draft-${s.id}`">
      <div class="min-w-0 flex-1">
        <h2 :id="`flow-draft-${s.id}`" class="font-title text-lg font-semibold text-(--ui-text-highlighted)"><bdi>{{ text.sprint(s) }}</bdi></h2>
        <p v-if="s.person || s.by" class="mb-0.5 mt-1 flex items-center gap-2 text-[14px] font-medium text-(--ui-text)"><CollabAvatar :person="s.person || s.by" size="xs" aria-hidden="true" /><bdi>{{ s.person ? $t('flow.sprint.forPerson', { name: s.person.name }) : $t('flow.from', { name: s.by!.name }) }}</bdi></p>
        <p class="text-[14px] text-(--ui-text-muted)">{{ [text.range(s.starts_on, s.ends_on), $t('flow.taskCount', { count: count(s) }, count(s)), $t('flow.sprint.draft')].join(' · ') }}</p>
      </div>
      <UButton v-if="s.manage" size="lg" color="neutral" :variant="active ? 'outline' : 'solid'" @click="emit('plan', s)">{{ $t('flow.sprint.prepareStart') }}</UButton>
    </section>

    <section v-if="past.length" class="w-full max-w-3xl" aria-labelledby="flow-past">
      <h2 id="flow-past" class="mb-2 px-1 text-[13px] font-semibold text-(--ui-text-muted)">{{ $t('flow.sprint.past') }}</h2>
      <ul class="rounded-[22px] border border-(--ui-border) bg-(--ui-bg) p-1.5">
        <li v-for="s in past" :key="s.id">
          <NuxtLink :to="`/flow?view=sprints&result=${s.id}`" class="flex min-h-16 items-center gap-3 rounded-2xl px-3 hover:bg-(--ui-bg-elevated)">
            <svg viewBox="0 0 36 36" class="size-9 shrink-0 -rotate-90" aria-hidden="true"><circle cx="18" cy="18" r="15" fill="none" stroke="var(--cloudy-flow-lane)" stroke-width="5" /><circle v-if="s.done" cx="18" cy="18" r="15" fill="none" stroke="var(--cloudy-flow-work)" stroke-width="5" stroke-linecap="round" pathLength="100" :stroke-dasharray="`${pct(s)} 101`" /></svg>
            <span class="min-w-0 flex-1"><span class="block truncate font-medium text-(--ui-text-highlighted)"><bdi>{{ text.sprintOf(s) }}</bdi></span><span class="block text-[13.5px] text-(--ui-text-muted)">{{ text.range(s.starts_on, s.ends_on) }}</span></span>
            <bdi class="shrink-0 font-semibold tabular-nums text-(--ui-text)">{{ s.done }} / {{ s.total }}</bdi>
            <UIcon name="i-lucide-chevron-right" class="size-5 shrink-0 text-(--ui-text-dimmed) rtl:rotate-180" />
          </NuxtLink>
        </li>
      </ul>
    </section>

    <UModal v-if="active" v-model:open="ending" :title="$t('flow.sprint.endTitle', { sprint: text.sprint(active) })" :description="lists.open.length ? $t('flow.sprint.endBody', { count: lists.open.length }, lists.open.length) : $t('flow.sprint.endAllDone')">
      <template #footer>
        <UButton color="neutral" :loading="busy" @click="end">{{ $t('flow.sprint.endNow') }}</UButton>
        <UButton color="neutral" variant="ghost" @click="ending = false">{{ $t('common.cancel') }}</UButton>
      </template>
    </UModal>
  </div>
</template>
