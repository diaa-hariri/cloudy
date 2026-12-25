<script setup lang="ts">
import type { FlowResult, Person } from '~/utils/types'

// What an ended sprint achieved. The lists were copied when it ended and never change; the unfinished tasks
// themselves stay as they were, and can go into the next sprint.
const props = defineProps<{ id: string }>()
const emit = defineEmits<{ plan: [string[], Person | null] }>()
const flow = useFlow()
const text = useFlowText()
const { say } = useWords()
const res = ref<FlowResult | null>(null)
const failed = ref(false)
async function load() {
  failed.value = false
  res.value = null
  try {
    res.value = await flow.sprint.result(props.id)
  } catch {
    failed.value = true
  }
}
watch(() => props.id, load, { immediate: true })
const pct = computed(() => (res.value?.sprint.total ? Math.round((res.value.sprint.done! / res.value.sprint.total) * 100) : 0))
const parts = computed(() => (['done', 'left'] as const).map((key) => ({ key, tasks: (res.value?.tasks ?? []).filter((x) => x.done === (key === 'done')) })).filter((p) => p.tasks.length))
// Still unfinished today and in no other open sprint: those can go on.
const carry = computed(() => (res.value?.sprint.manage ? res.value.tasks : []).filter((x) => {
  const now = flow.taskMap.value.get(x.id)
  return x.open && now && !flow.rests(now) && !now.deleted && !now.done_at && !now.in_other_sprint && !flow.openSprints.value.some((s) => s.id === now.sprint)
}).map((x) => x.id))
const mood = computed(() => (pct.value >= 85 ? 'great' : pct.value >= 60 ? 'good' : 'busy'))
</script>

<template>
  <div class="flex max-w-3xl flex-col gap-6">
    <div v-if="failed" class="flex flex-col items-center gap-3 py-12 text-center"><p class="text-(--ui-text-muted)">{{ $t('common.loadFailed') }}</p><UButton color="neutral" variant="outline" @click="load">{{ $t('common.retry') }}</UButton></div>
    <div v-else-if="!res" class="sk h-64 rounded-[22px] bg-(--ui-bg-elevated)" role="status" :aria-label="$t('common.loading')" />
    <template v-else>
      <section class="flex flex-col items-center gap-3 rounded-[22px] border border-(--ui-border) bg-(--ui-bg) p-6 text-center">
        <svg viewBox="0 0 160 160" class="size-40" role="img" :aria-label="$t('flow.sprint.score', { done: res.sprint.done, total: res.sprint.total }, res.sprint.done ?? 0)">
          <g transform="rotate(-90 80 80)" fill="none" stroke-width="13" stroke-linecap="round"><circle cx="80" cy="80" r="68" stroke="var(--cloudy-flow-lane)" /><circle v-if="pct" cx="80" cy="80" r="68" stroke="var(--cloudy-flow-work)" pathLength="100" :stroke-dasharray="`${pct} 101`" /></g>
          <text x="80" y="84" text-anchor="middle" direction="ltr" class="fill-(--ui-text-highlighted) font-title text-[30px] font-bold">{{ res.sprint.done }} / {{ res.sprint.total }}</text>
          <text x="80" y="104" text-anchor="middle" class="fill-(--ui-text-muted) text-[12.5px]">{{ $t('flow.sprint.tasksDone', res.sprint.done ?? 0) }}</text>
        </svg>
        <p v-if="res.sprint.person || res.sprint.by" class="flex items-center gap-2 text-[14px] font-medium text-(--ui-text)"><CollabAvatar :person="res.sprint.person || res.sprint.by" size="xs" aria-hidden="true" /><bdi>{{ res.sprint.person ? $t('flow.sprint.forPerson', { name: res.sprint.person.name }) : $t('flow.from', { name: res.sprint.by!.name }) }}</bdi></p>
        <h2 class="font-title text-xl font-semibold text-(--ui-text-highlighted)">{{ $t(`flow.mood.${mood}`) }}</h2>
        <p class="text-[14.5px] text-(--ui-text-muted)">{{ $t(res.sprint.closed_by === 'auto' ? 'flow.sprint.closedAuto' : 'flow.sprint.closedManual', { date: text.within(isoDay(new Date(Date.parse(res.sprint.closed_at!) - (res.sprint.closed_by === 'auto' ? 1000 : 0)))) }) }}</p>
        <p class="flex items-center gap-1.5 text-[13.5px] text-(--ui-text-muted)"><UIcon name="i-lucide-lock" class="size-4 shrink-0" />{{ $t('flow.sprint.frozen') }}</p>
      </section>
      <div v-if="carry.length" class="flex flex-wrap items-center gap-3 rounded-[22px] bg-(--app-tint) p-4">
        <p class="min-w-0 flex-1 text-[15px] text-(--app-on-tint)">{{ $t('flow.sprint.leftKept', { count: carry.length }, carry.length) }}</p>
        <UButton color="neutral" @click="emit('plan', carry, res.sprint.person)">{{ $t('flow.sprint.addToNext') }}</UButton>
      </div>
      <section v-for="p in parts" :key="p.key" :aria-labelledby="`flow-r-${p.key}`">
        <h2 :id="`flow-r-${p.key}`" class="mb-2 px-1 text-[13px] font-semibold text-(--ui-text-muted)">{{ p.key === 'done' ? $t('flow.doneTitle') : $t('flow.sprint.unfinished') }} · {{ p.tasks.length }}</h2>
        <ul class="rounded-[22px] border border-(--ui-border) bg-(--ui-bg) px-4 py-2">
          <li v-for="x in p.tasks" :key="x.id" class="flex min-h-12 items-center gap-3 py-1.5">
            <UIcon :name="p.key === 'done' ? 'i-lucide-circle-check' : 'i-lucide-circle'" class="size-5 shrink-0" :class="p.key === 'done' ? 'text-(--app-on-tint)' : 'text-(--ui-text-dimmed)'" />
            <span class="min-w-0 flex-1 text-[15px] text-(--ui-text) [overflow-wrap:anywhere]"><bdi>{{ say(x, 'title') }}</bdi></span>
            <span v-if="x.project_name" class="flex max-w-[40%] shrink-0 items-center gap-1.5 text-[13px] text-(--ui-text-muted)"><span class="size-2 shrink-0 rounded-[3px]" :style="{ background: flowColor(x.project_color) }" aria-hidden="true" /><span class="truncate"><bdi>{{ say(x, 'project_name') }}</bdi></span></span>
          </li>
        </ul>
      </section>
    </template>
  </div>
</template>
