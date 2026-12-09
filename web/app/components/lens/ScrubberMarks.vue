<script setup lang="ts">
// The scrubber's year labels and month dots: their own component, so they are not redrawn while the
// gallery scrolls (only the position line moves).
defineProps<{ marks: { month: string; y: number; label: string | null; dot: boolean }[] }>()
</script>

<template>
  <template v-for="m in marks" :key="m.month">
    <span v-if="m.label" class="pointer-events-none absolute start-0 end-5 -translate-y-full pb-1 text-center text-[12.5px] font-bold leading-none text-(--cloudy-accent) tabular-nums" :style="{ top: `${m.y}px` }">{{ m.label }}</span>
    <span v-if="m.dot" class="pointer-events-none absolute end-3 size-1.5 -translate-y-1/2 rounded-full bg-(--ui-text-dimmed)/60" :style="{ top: `${m.y}px` }" />
  </template>
</template>
