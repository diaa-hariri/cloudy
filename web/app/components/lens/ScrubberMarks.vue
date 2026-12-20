<script setup lang="ts">
import type { RulerLabel } from '~/components/lens/Scrubber.vue'

// The ruler's labels and ticks: their own component, so they are not redrawn while the gallery scrolls (only
// the thumb and the bubble move). Labels end at the ticks, centred on them; the current year and month are
// marked. Years read stronger than months, decades than other years.
defineProps<{
  labels: RulerLabel[]
  yearTicks: { year: string; y: number }[]
  monthTicks: number[]
  currentYear: string
  currentMonth: string
}>()
const decade = (year: string) => Number(year) % 10 === 0
</script>

<template>
  <span
    v-for="l in labels"
    :key="l.key"
    class="pointer-events-none absolute start-1 end-[30px] flex h-3.5 items-center justify-end leading-none tabular-nums transition-colors duration-150"
    :class="
      l.year
        ? l.text === currentYear
          ? 'text-[12px] font-bold text-(--cloudy-accent)'
          : `text-[12px] font-semibold ${decade(l.text) ? 'text-(--ui-text-toned)' : 'text-(--ui-text-muted)'}`
        : l.month === currentMonth
          ? 'text-[11px] font-semibold capitalize text-(--cloudy-accent)'
          : 'text-[11px] font-medium capitalize text-(--ui-text-muted)'
    "
    :style="{ top: `${l.top}px` }"
  >{{ l.text }}</span>
  <span
    v-for="t in yearTicks"
    :key="t.year"
    class="pointer-events-none absolute end-[13px] h-px w-[9px] -translate-y-1/2"
    :class="t.year === currentYear ? 'h-0.5 bg-(--cloudy-accent)' : 'bg-(--ui-text-dimmed)'"
    :style="{ top: `${t.y}px` }"
  />
  <span v-for="y in monthTicks" :key="y" class="pointer-events-none absolute end-[17px] h-px w-1 -translate-y-1/2 bg-(--ui-text-dimmed)/60" :style="{ top: `${y}px` }" />
</template>
