<script setup lang="ts">
import type { FlowTask } from '~/utils/types'

// A white card of tasks. Long lists are built as they are scrolled to.
const props = defineProps<{ tasks: FlowTask[]; label: string; selected?: string | null; hideProject?: boolean; hideSprint?: boolean }>()
const emit = defineEmits<{ toggle: [FlowTask]; open: [FlowTask]; day: [FlowTask] }>()
const STEP = 60
const shown = ref(STEP)
const more = ref<HTMLElement | null>(null)
let watcher: IntersectionObserver | undefined
onMounted(() => {
  watcher = new IntersectionObserver((e) => e.some((x) => x.isIntersecting) && (shown.value += STEP), { rootMargin: '800px' })
})
// Observed again after each step, so a sentinel still in view asks for the next one.
watch([more, shown], () => {
  watcher?.disconnect()
  if (more.value) watcher?.observe(more.value)
}, { flush: 'post' })
onBeforeUnmount(() => watcher?.disconnect())
</script>

<template>
  <div class="rounded-[22px] border border-(--ui-border) bg-(--ui-bg) p-1.5">
    <ul :aria-label="label">
      <FlowTaskRow v-for="t in tasks.slice(0, shown)" :key="t.id" :task="t" :selected="selected === t.id" :hide-project="hideProject" :hide-sprint="hideSprint" @toggle="emit('toggle', t)" @open="emit('open', t)" @day="emit('day', t)" />
    </ul>
    <div v-if="tasks.length > shown" ref="more" class="h-px" />
  </div>
</template>
