<script setup lang="ts">
import type { FlowStatus } from '~/utils/types'

// The statuses of this server, for its administrators: names, colours, order. Each change is saved at once.
const open = defineModel<boolean>('open', { default: false })
const flow = useFlow()
const text = useFlowText()
const list = flow.statuses
const adding = ref('')
const color = ref<string>('cyan')
const busy = ref(false)
type Answer = { statuses: FlowStatus[] }
async function run(call: Parameters<typeof flow.changeStatuses>[0]) {
  busy.value = true
  const ok = await flow.changeStatuses(call)
  busy.value = false
  return ok
}
async function add() {
  const name = adding.value.replace(/\s+/g, ' ').trim()
  if (name && await run((api) => api.post<Answer>('/flow/statuses', { id: newId(), name, color: color.value }))) adding.value = ''
}
function rename(s: FlowStatus, e: Event) {
  const field = e.target as HTMLInputElement
  const name = field.value.replace(/\s+/g, ' ').trim()
  const own = FLOW_STATUSES.includes(s.id)
  // Read in this language; left as it is, nothing is sent and the name stays as it was given.
  const before = text.status(s.id)
  if (name === before) return
  if (!name && !own) return void (field.value = before)
  run((api) => api.patch<Answer>(`/flow/statuses/${s.id}`, { name: name || null })).then(() => (field.value = text.status(s.id)))
}
function move(n: number, by: number) {
  const ids = list.value.map((s) => s.id)
  ids.splice(n + by, 0, ...ids.splice(n, 1))
  run((api) => api.post<Answer>('/flow/statuses/order', { ids }))
}
</script>

<template>
  <UModal v-model:open="open" :title="$t('flow.statuses.title')" :description="$t('flow.statuses.help')" :ui="{ body: 'max-h-[65dvh] overflow-y-auto' }">
    <template #body>
      <div data-app="flow" class="flex flex-col gap-4">
        <ul class="flex flex-col gap-2">
          <li v-for="(s, n) in list" :key="s.id" class="flex items-center gap-1.5">
            <FlowColorMenu :model-value="s.color" :disabled="busy" :label="$t('flow.statuses.colorOf', { name: text.status(s.id) })" @update:model-value="(c) => run((api) => api.patch<Answer>(`/flow/statuses/${s.id}`, { color: c }))" />
            <UInput :model-value="text.status(s.id)" class="min-w-0 flex-1" maxlength="60" dir="auto" :aria-label="$t('flow.statuses.nameOf', { name: text.status(s.id) })" @change="(e: Event) => rename(s, e)" />
            <Translation app="flow" kind="status" :row="s" field="name" can-edit icon />
            <UButton color="neutral" variant="ghost" icon="i-lucide-chevron-up" :disabled="busy || !n" :aria-label="$t('flow.statuses.up', { name: text.status(s.id) })" @click="move(n, -1)" />
            <UButton color="neutral" variant="ghost" icon="i-lucide-chevron-down" :disabled="busy || n === list.length - 1" :aria-label="$t('flow.statuses.down', { name: text.status(s.id) })" @click="move(n, 1)" />
            <UButton color="neutral" variant="ghost" icon="i-lucide-trash-2" :disabled="busy || s.id === 'todo' || s.id === 'done'" :aria-label="$t('flow.statuses.remove', { name: text.status(s.id) })" @click="run((api) => api.del<Answer>(`/flow/statuses/${s.id}`))" />
          </li>
        </ul>
        <form class="flex items-center gap-1.5 border-t border-(--ui-border) pt-4" @submit.prevent="add">
          <FlowColorMenu v-model="color" :label="$t('flow.color')" />
          <UInput v-model="adding" class="min-w-0 flex-1" maxlength="60" :placeholder="$t('flow.statuses.new')" :aria-label="$t('flow.statuses.new')" :dir="adding ? 'auto' : undefined" />
          <UButton type="submit" color="neutral" icon="i-lucide-plus" :disabled="busy || !adding.trim()">{{ $t('flow.statuses.add') }}</UButton>
        </form>
      </div>
    </template>
  </UModal>
</template>
