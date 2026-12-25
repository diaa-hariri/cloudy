<script setup lang="ts">
// The sprint's track (design "Flow"): the outer lane is the time gone by, the inner one the work done.
const props = defineProps<{ time: number; work: number; done: number; total: number }>()
// A stadium drawn clockwise from the top centre, inset by `i`.
const lane = (i: number) => {
  const r = 64 - i
  return `M136 ${4 + i}H${204}A${r} ${r} 0 0 1 204 ${132 - i}H68A${r} ${r} 0 0 1 68 ${4 + i}Z`
}
const dash = (p: number) => `${Math.min(100, p)} 101`
</script>

<template>
  <figure class="flex flex-col items-center gap-3">
    <svg viewBox="0 0 272 136" class="w-full max-w-[290px]" role="img" :aria-label="$t('flow.sprint.trackLabel', { time: props.time, work: props.work })">
      <g fill="none" stroke-width="10" stroke-linecap="round">
        <path :d="lane(3)" stroke="var(--cloudy-flow-lane)" /><path :d="lane(20)" stroke="var(--cloudy-flow-lane)" />
        <path v-if="time" class="flow-lane" :d="lane(3)" pathLength="100" stroke="var(--cloudy-flow-time)" :stroke-dasharray="dash(time)" />
        <path v-if="work" class="flow-lane" :d="lane(20)" pathLength="100" stroke="var(--cloudy-flow-work)" :stroke-dasharray="dash(work)" />
      </g>
      <text x="136" y="70" text-anchor="middle" class="fill-(--ui-text-highlighted) font-title text-[30px] font-bold" direction="ltr">{{ done }} / {{ total }}</text>
      <text x="136" y="90" text-anchor="middle" class="fill-(--ui-text-muted) text-[13px]">{{ $t('flow.sprint.tasksDone', done) }}</text>
    </svg>
    <figcaption class="flex flex-wrap justify-center gap-x-4 gap-y-1 text-[13px] text-(--ui-text)">
      <span class="inline-flex items-center gap-1.5"><span class="h-1.5 w-4 rounded-full bg-(--cloudy-flow-time)" />{{ $t('flow.sprint.time', { n: time }) }}</span>
      <span class="inline-flex items-center gap-1.5"><span class="h-1.5 w-4 rounded-full bg-(--cloudy-flow-work)" />{{ $t('flow.sprint.work', { n: work }) }}</span>
    </figcaption>
  </figure>
</template>

<style scoped>
.flow-lane { animation: flow-lane 1.1s cubic-bezier(0.3, 0.7, 0.2, 1) both; transition: stroke-dasharray 0.5s ease; }
@keyframes flow-lane { from { stroke-dasharray: 0 101; } }
@media (prefers-reduced-motion: reduce) { .flow-lane { animation: none; transition: none; } }
</style>
