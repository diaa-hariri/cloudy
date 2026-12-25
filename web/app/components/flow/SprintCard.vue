<script setup lang="ts">
import type { FlowSprint } from '~/utils/types'

// A sprint among others: whose it is, its days, and work against time as two lanes. A draft opens its preparation.
const props = defineProps<{ sprint: FlowSprint }>()
const emit = defineEmits<{ plan: [] }>()
const { t } = useI18n()
const flow = useFlow()
const text = useFlowText()
const p = computed(() => sprintProgress(props.sprint, flow.working.value, flow.today.value))
const who = computed(() => props.sprint.person || props.sprint.by)
const running = computed(() => props.sprint.state === 'active')
const line = computed(() => [
  text.range(props.sprint.starts_on, props.sprint.ends_on),
  running.value ? t('flow.sprint.dayOf', { day: p.value.day, days: p.value.days }) : t('flow.taskCount', { count: p.value.total }, p.value.total),
].join(' · '))
</script>

<template>
  <article class="relative flex flex-col gap-3 rounded-[22px] border bg-(--ui-bg) p-5" :class="running ? 'border-(--ui-border) hover:border-(--ui-border-accented)' : 'border-dashed border-(--ui-border-accented)'">
    <div class="flex items-start gap-3">
      <div class="min-w-0 flex-1">
        <h3 class="font-title text-lg font-semibold text-(--ui-text-highlighted)">
          <NuxtLink v-if="running" :to="`/flow?view=sprints&sprint=${sprint.id}`" class="after:absolute after:inset-0 after:rounded-[22px]"><bdi>{{ text.sprint(sprint) }}</bdi></NuxtLink>
          <bdi v-else>{{ text.sprint(sprint) }}</bdi>
        </h3>
        <p v-if="who" class="mt-1 flex items-center gap-2 text-[14px] font-medium text-(--ui-text)"><CollabAvatar :person="who" size="xs" aria-hidden="true" /><bdi>{{ sprint.person ? $t('flow.sprint.forPerson', { name: who.name }) : $t('flow.from', { name: who.name }) }}</bdi></p>
        <p class="mt-1 text-[13.5px] text-(--ui-text-muted)">{{ line }}</p>
      </div>
      <UIcon v-if="running" name="i-lucide-chevron-right" class="mt-1 size-5 shrink-0 text-(--ui-text-dimmed) rtl:rotate-180" />
    </div>
    <template v-if="running">
      <div role="img" :aria-label="$t('flow.sprint.trackLabel', { time: p.time, work: p.work })" class="flex flex-col gap-1.5">
        <span v-for="lane in [{ n: p.time, c: 'time' }, { n: p.work, c: 'work' }]" :key="lane.c" class="block h-1.5 overflow-hidden rounded-full bg-(--cloudy-flow-lane)"><span class="block h-full rounded-full" :style="{ width: `${lane.n}%`, background: `var(--cloudy-flow-${lane.c})` }" /></span>
      </div>
      <p class="flex items-center justify-between gap-3 text-[14px]"><span :class="p.pace === 'behind' ? 'text-(--cloudy-flow-sun-text)' : 'text-(--ui-text)'">{{ $t(`flow.pace.${p.pace}.title`) }}</span><span class="font-semibold tabular-nums text-(--ui-text)">{{ $t('flow.dayProgress', { done: p.done, total: p.total }, p.done) }}</span></p>
    </template>
    <UButton v-else-if="sprint.manage" class="self-start" color="neutral" variant="outline" @click="emit('plan')">{{ $t('flow.sprint.prepareStart') }}</UButton>
  </article>
</template>
