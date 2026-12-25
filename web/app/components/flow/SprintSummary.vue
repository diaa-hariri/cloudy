<script setup lang="ts">
import type { FlowSprint } from '~/utils/types'

// A running sprint at a glance: its days, the track and the pace, in calm words.
const props = defineProps<{ sprint: FlowSprint }>()
const flow = useFlow()
const text = useFlowText()
const p = computed(() => sprintProgress(props.sprint, flow.working.value, flow.today.value))
</script>

<template>
  <div class="flex flex-col gap-4">
    <div>
      <h2 class="font-title text-xl font-semibold text-(--ui-text-highlighted)"><bdi>{{ text.sprint(sprint) }}</bdi></h2>
      <p v-if="sprint.person || sprint.by" class="mb-1 mt-1 flex items-center gap-2 text-[14px] font-medium text-(--ui-text)"><CollabAvatar :person="sprint.person || sprint.by" size="xs" aria-hidden="true" /><bdi>{{ sprint.person ? $t('flow.sprint.forPerson', { name: sprint.person.name }) : $t('flow.from', { name: sprint.by!.name }) }}</bdi></p>
      <p class="mt-1 text-[14px] text-(--ui-text-muted)">{{ [text.range(sprint.starts_on, sprint.ends_on), $t('flow.sprint.dayOf', { day: p.day, days: p.days }), p.left ? $t('flow.sprint.daysLeft', { count: p.left }, p.left) : $t('flow.sprint.lastDay')].join(' · ') }}</p>
    </div>
    <FlowSprintTrack :time="p.time" :work="p.work" :done="p.done" :total="p.total" />
    <div class="rounded-2xl px-4 py-3" :class="p.pace === 'behind' ? 'bg-(--cloudy-flow-sun-tint)' : 'bg-(--ui-bg-elevated)'">
      <p class="font-semibold" :class="p.pace === 'behind' ? 'text-(--cloudy-flow-sun-text)' : 'text-(--ui-text-highlighted)'">{{ $t(`flow.pace.${p.pace}.title`) }}</p>
      <p class="mt-0.5 text-[14px] text-(--ui-text)">{{ $t(`flow.pace.${p.pace}.body`) }}</p>
    </div>
  </div>
</template>
