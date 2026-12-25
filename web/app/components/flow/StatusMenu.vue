<script setup lang="ts">
import type { DropdownMenuItem } from '@nuxt/ui'
import type { FlowTask } from '~/utils/types'

// Where a task stands. "Completed" is the same thing as its circle; administrators also change the list from here.
const props = defineProps<{ task: FlowTask }>()
const emit = defineEmits<{ edit: [] }>()
const { t } = useI18n()
const flow = useFlow()
const text = useFlowText()
const items = computed<DropdownMenuItem[][]>(() => [
  flow.statuses.value.map((s) => ({ id: s.id, label: text.status(s.id), type: 'checkbox' as const, checked: s.id === props.task.status, slot: 'status' as const, onSelect: () => { if (s.id !== props.task.status) flow.setStatus(props.task.id, s.id) } })),
  ...(flow.planForOthers.value ? [[{ label: t('flow.statuses.edit'), icon: 'i-lucide-settings-2', onSelect: () => emit('edit') }]] : []),
])
</script>

<template>
  <UDropdownMenu :items="items" :modal="false" :content="{ align: 'start' }" :ui="{ content: 'min-w-56' }">
    <UButton color="neutral" variant="soft" class="rounded-full" size="lg" trailing-icon="i-lucide-chevron-down"><FlowStatusDot :id="task.status" /><span class="sr-only">{{ $t('flow.statusLabel') }}</span><bdi>{{ text.status(task.status) }}</bdi></UButton>
    <template #status-leading="{ item }"><FlowStatusDot :id="String((item as { id?: string }).id)" class="my-1" /></template>
  </UDropdownMenu>
</template>
