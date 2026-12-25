<script setup lang="ts">
import type { FlowTask } from '~/utils/types'

// My Day (design "Flow"): what is dated today or was put here by hand, then what is left from earlier days,
// dates unchanged, then what was done.
defineProps<{ selected?: string | null }>()
const emit = defineEmits<{ toggle: [FlowTask]; open: [FlowTask]; day: [FlowTask[]]; result: [string]; choose: [] }>()
const flow = useFlow()
const text = useFlowText()
const { today, active } = flow
const mine = computed(() => flow.tasks.value.filter((t) => ofDay(t, today.value)))
const open = computed(() => mine.value.filter((t) => !t.done_at).sort((a, b) => b.priority - a.priority || Number(a.scheduled_on !== today.value) - Number(b.scheduled_on !== today.value) || a.created_at.localeCompare(b.created_at)))
const done = computed(() => mine.value.filter((t) => t.done_at).sort((a, b) => b.done_at!.localeCompare(a.done_at!)))
const earlier = computed(() => flow.tasks.value.filter((t) => fromEarlier(t, today.value)).sort(byDate))
const earlierOpen = ref(true)
const doneOpen = ref(false)
// Enough thin bars to count at a glance; beyond, one bar.
const bars = computed(() => (mine.value.length <= 16 ? mine.value.length : 0))

// A sprint that ended by itself is announced once, for two weeks.
const seen = ref(localStorage.getItem('flow-sprint-seen'))
const ended = computed(() => flow.sprints.value.find((s) => s.state === 'ended' && s.closed_by === 'auto' && s.id !== seen.value && Date.now() - Date.parse(s.closed_at!) < 14 * 86_400_000))
function read(id: string) {
  localStorage.setItem('flow-sprint-seen', id)
  seen.value = id
}
</script>

<template>
  <div class="flex flex-col gap-5">
    <div v-if="mine.length" role="img" :aria-label="$t('flow.dayProgress', { done: done.length, total: mine.length }, done.length)" class="flex h-1.5 gap-1.5">
      <template v-if="bars"><span v-for="n in bars" :key="n" class="h-full flex-1 rounded-full transition-colors" :class="n <= done.length ? 'bg-(--cloudy-flow-work)' : 'bg-(--cloudy-flow-lane)'" /></template>
      <span v-else class="h-full flex-1 overflow-hidden rounded-full bg-(--cloudy-flow-lane)"><span class="block h-full rounded-full bg-(--cloudy-flow-work)" :style="{ width: (done.length / mine.length) * 100 + '%' }" /></span>
    </div>

    <div v-if="ended" class="flex flex-wrap items-center gap-3 rounded-[22px] bg-(--app-tint) p-4">
      <UIcon name="i-lucide-flag" class="size-5 shrink-0 text-(--app-on-tint)" />
      <p class="min-w-0 flex-1 text-[15px] text-(--app-on-tint)"><strong class="font-semibold">{{ $t('flow.sprint.endedAlone', { sprint: text.sprint(ended) }) }}</strong> {{ $t('flow.sprint.score', { done: ended.done, total: ended.total }, ended.done ?? 0) }}</p>
      <UButton color="neutral" size="sm" @click="emit('result', ended.id); read(ended.id)">{{ $t('flow.sprint.seeResult') }}</UButton>
      <UButton icon="i-lucide-x" color="neutral" variant="ghost" size="sm" :aria-label="$t('common.close')" @click="read(ended.id)" />
    </div>

    <FlowList v-if="open.length" :tasks="open" :label="$t('flow.nav.day')" :selected="selected" @day="(t) => emit('day', [t])" @toggle="(t) => emit('toggle', t)" @open="(t) => emit('open', t)" />
    <div v-else-if="done.length" class="mi-rise flex flex-col items-center gap-2 rounded-[22px] border border-(--ui-border) bg-(--ui-bg) px-6 py-10 text-center">
      <span class="mi-stamp flex size-14 items-center justify-center rounded-full bg-(--app-tint) text-(--app-on-tint)"><UIcon name="i-lucide-check" class="size-7" /></span>
      <h2 class="font-title text-xl font-semibold text-(--ui-text-highlighted)">{{ $t('flow.dayDoneTitle') }}</h2>
      <p class="text-(--ui-text-muted)">{{ $t('flow.dayDoneBody', { count: done.length }, done.length) }}</p>
    </div>
    <AppEmptyState v-else app="flow" :title="$t('flow.dayEmptyTitle')" :body="$t('flow.dayEmptyBody')" />

    <UButton v-if="active.length" class="self-start" color="neutral" variant="outline" icon="i-cloudy-track" @click="emit('choose')">{{ $t('flow.chooseFromSprint') }}</UButton>

    <section v-if="earlier.length" aria-labelledby="flow-earlier">
      <div class="mb-2 flex min-h-11 items-center justify-between gap-2 px-1">
        <h2 id="flow-earlier"><button type="button" class="flex min-h-11 items-center gap-1.5 text-[13px] font-semibold text-(--ui-text-muted)" :aria-expanded="earlierOpen" @click="earlierOpen = !earlierOpen">{{ $t('flow.earlier', { count: earlier.length }, earlier.length) }}<UIcon name="i-lucide-chevron-down" class="size-4 transition-transform" :class="earlierOpen ? '' : '-rotate-90 rtl:rotate-90'" /></button></h2>
        <UButton variant="ghost" color="neutral" class="text-(--app-on-tint)" @click="emit('day', earlier)">{{ $t('flow.pickAllUp') }}</UButton>
      </div>
      <FlowList v-if="earlierOpen" :tasks="earlier" :label="$t('flow.earlier', { count: earlier.length }, earlier.length)" :selected="selected" @toggle="(t) => emit('toggle', t)" @open="(t) => emit('open', t)" @day="(t) => emit('day', [t])" />
    </section>

    <section v-if="done.length" aria-labelledby="flow-done-today">
      <h2 id="flow-done-today" class="px-1"><button type="button" class="flex min-h-11 items-center gap-1.5 text-[13px] font-semibold text-(--ui-text-muted)" :aria-expanded="doneOpen" @click="doneOpen = !doneOpen">{{ $t('flow.doneToday', { count: done.length }, done.length) }}<UIcon name="i-lucide-chevron-down" class="size-4 transition-transform" :class="doneOpen ? '' : '-rotate-90 rtl:rotate-90'" /></button></h2>
      <FlowList v-if="doneOpen" :tasks="done" :label="$t('flow.doneToday', { count: done.length }, done.length)" :selected="selected" @toggle="(t) => emit('toggle', t)" @open="(t) => emit('open', t)" @day="(t) => emit('day', [t])" />
    </section>
  </div>
</template>
