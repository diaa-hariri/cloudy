<script setup lang="ts">
import type { FlowProject } from '~/utils/types'

// Projects (design "Flow"): how far each one is and what comes next. Archived ones are kept below.
const emit = defineEmits<{ create: [] }>()
const flow = useFlow()
const text = useFlowText()
const { say } = useWords()
const card = (p: FlowProject) => {
  const mine = flow.tasks.value.filter((t) => t.project === p.id)
  const open = mine.filter((t) => !t.done_at).sort(byDate)
  return { ...p, open: open.length, done: mine.length - open.length, next: open[0] }
}
const cards = computed(() => flow.projects.value.filter((p) => !p.archived).map(card))
const archived = computed(() => flow.projects.value.filter((p) => p.archived))
</script>

<template>
  <div class="flex flex-col gap-6">
    <ul class="grid gap-3 sm:grid-cols-2 2xl:grid-cols-3">
      <li v-for="p in cards" :key="p.id">
        <NuxtLink :to="`/flow?project=${p.id}`" class="flex h-full flex-col gap-3 rounded-[22px] border border-(--ui-border) bg-(--ui-bg) p-4 transition-colors hover:border-(--ui-border-accented)">
          <span class="flex items-center gap-3">
            <FlowInitial :name="say(p, 'name')" :color="p.color" size="lg" />
            <span class="min-w-0 flex-1"><span class="block truncate font-title text-lg font-semibold text-(--ui-text-highlighted)"><bdi>{{ say(p, 'name') }}</bdi></span><span class="block text-[13.5px] text-(--ui-text-muted)">{{ $t('flow.toDo', { count: p.open }, p.open) }} · {{ $t('flow.doneCount', { count: p.done }, p.done) }}</span></span>
            <FlowPeople v-if="p.members.length" :people="p.members" :label="$t('flow.members')" />
          </span>
          <span v-if="p.owner" class="flex flex-wrap items-center gap-x-2 text-[13.5px] text-(--ui-text-muted)"><span class="font-medium text-(--ui-text)"><bdi>{{ $t('flow.from', { name: p.owner.name || p.owner.initials }) }}</bdi></span><span v-if="p.access === 'limited'" class="inline-flex items-center gap-1"><UIcon name="i-lucide-eye-off" class="size-3.5" />{{ $t('flow.onlyMine') }}</span></span>
          <span class="h-1.5 overflow-hidden rounded-full bg-(--cloudy-flow-lane)" aria-hidden="true"><span class="block h-full rounded-full" :style="{ width: (p.done / Math.max(1, p.open + p.done)) * 100 + '%', background: flowColor(p.color) }" /></span>
          <span class="flex items-center gap-2 text-[14px] text-(--ui-text-muted)"><template v-if="p.next"><UIcon name="i-lucide-corner-down-right" class="size-4 shrink-0 rtl:-scale-x-100" /><span class="min-w-0 flex-1 truncate"><bdi>{{ say(p.next, 'title') }}</bdi></span><span v-if="p.next.scheduled_on" class="shrink-0">{{ text.day(p.next.scheduled_on) }}</span></template><template v-else>{{ $t('flow.nothingPlanned') }}</template></span>
        </NuxtLink>
      </li>
      <li><button type="button" class="flex h-full min-h-32 w-full flex-col items-center justify-center gap-2 rounded-[22px] border border-dashed border-(--ui-border-accented) text-(--ui-text-muted) hover:bg-(--ui-bg)" @click="emit('create')"><UIcon name="i-lucide-plus" class="size-6" />{{ $t('flow.newProject') }}</button></li>
    </ul>
    <section v-if="archived.length" aria-labelledby="flow-archived">
      <h2 id="flow-archived" class="mb-2 px-1 text-[13px] font-semibold text-(--ui-text-muted)">{{ $t('flow.archived') }}</h2>
      <ul class="rounded-[22px] border border-(--ui-border) bg-(--ui-bg) p-1.5">
        <li v-for="p in archived" :key="p.id"><NuxtLink :to="`/flow?project=${p.id}`" class="flex min-h-12 items-center gap-3 rounded-2xl px-3 hover:bg-(--ui-bg-elevated)"><FlowInitial :name="say(p, 'name')" :color="p.color" /><span class="truncate"><bdi>{{ say(p, 'name') }}</bdi></span></NuxtLink></li>
      </ul>
    </section>
  </div>
</template>
