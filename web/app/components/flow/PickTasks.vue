<script setup lang="ts">
import type { FlowTask } from '~/utils/types'

// Choosing several tasks: by project for a sprint, by sprint for My Day. A task already in another open sprint is
// shown with the sprint it is in, and cannot be chosen.
const props = defineProps<{ tasks: FlowTask[]; bySprint?: boolean; blocked?: (t: FlowTask) => string | null; empty?: string }>()
const picked = defineModel<string[]>({ required: true })
const { t } = useI18n()
const { say } = useWords()
const flow = useFlow()
const text = useFlowText()
const words = ref('')
const groups = computed(() => {
  const q = words.value.trim().toLocaleLowerCase()
  const out = new Map<string, { name: string; color: string | null; tasks: FlowTask[] }>()
  for (const x of props.tasks) {
    if (q && !everyWording(x, 'title').toLocaleLowerCase().includes(q)) continue
    const s = props.bySprint ? flow.openSprints.value.find((y) => y.id === x.sprint) : null
    if (s) {
      if (!out.has(s.id)) out.set(s.id, { name: text.sprintOf(s), color: null, tasks: [] })
      out.get(s.id)!.tasks.push(x)
      continue
    }
    const p = x.project ? flow.projectMap.value.get(x.project) : null
    const key = p && !p.deleted ? p.id : 'none'
    if (!out.has(key)) out.set(key, { name: key === 'none' ? t('flow.noProject') : say(p!, 'name'), color: key === 'none' ? null : p!.color, tasks: [] })
    out.get(key)!.tasks.push(x)
  }
  return [...out.entries()].map(([key, g]) => ({ key, ...g }))
})
const reason = (x: FlowTask) => props.blocked?.(x) ?? null
const shown = ref(200)
function toggle(id: string) {
  picked.value = picked.value.includes(id) ? picked.value.filter((x) => x !== id) : [...picked.value, id]
}
</script>

<template>
  <div class="flex flex-col gap-4">
    <UInput v-if="tasks.length > 8" v-model="words" icon="i-lucide-search" class="w-full" :placeholder="$t('flow.searchTask')" :aria-label="$t('flow.searchTask')" />
    <fieldset v-for="g in groups" :key="g.key" class="min-w-0">
      <legend class="mb-1 flex items-center gap-2 px-1 text-[13px] font-semibold text-(--ui-text-muted)"><UIcon v-if="bySprint" name="i-cloudy-track" class="size-3.5" /><span v-else class="size-2 rounded-[3px]" :style="{ background: flowColor(g.color) }" aria-hidden="true" /><bdi>{{ g.name }}</bdi></legend>
      <label v-for="x in g.tasks.slice(0, shown)" :key="x.id" class="flex min-h-12 items-center gap-3 rounded-xl px-2" :class="reason(x) ? '' : 'cursor-pointer hover:bg-(--ui-bg-elevated)'">
        <UCheckbox :model-value="picked.includes(x.id)" :aria-label="say(x, 'title')" :disabled="!!reason(x)" @update:model-value="toggle(x.id)" />
        <span class="min-w-0 flex-1 text-[15px] [overflow-wrap:anywhere]" :class="reason(x) ? 'text-(--ui-text-muted)' : 'text-(--ui-text-highlighted)'"><bdi>{{ say(x, 'title') }}</bdi><span v-if="reason(x)" class="flex items-center gap-1.5 text-[13px]"><UIcon name="i-cloudy-track" class="size-3.5 shrink-0" /><bdi>{{ reason(x) }}</bdi></span></span>
        <span class="shrink-0 text-[13px] text-(--ui-text-muted)">{{ [x.scheduled_on ? text.day(x.scheduled_on) : '', x.priority ? $t(`flow.priority.${x.priority}`) : ''].filter(Boolean).join(' · ') }}</span>
      </label>
      <UButton v-if="g.tasks.length > shown" size="sm" color="neutral" variant="ghost" @click="shown += 200">{{ $t('flow.more') }}</UButton>
    </fieldset>
    <p v-if="!groups.length" class="py-6 text-center text-(--ui-text-muted)">{{ empty ?? $t('flow.nothingToAdd') }}</p>
  </div>
</template>
