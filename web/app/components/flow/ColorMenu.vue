<script setup lang="ts">
import type { DropdownMenuItem } from '@nuxt/ui'
import type { FlowColor } from '~/utils/types'

// A colour, shown as itself; the others by name.
const color = defineModel<string>({ required: true })
defineProps<{ label: string; disabled?: boolean }>()
const { t } = useI18n()
const items = computed<DropdownMenuItem[]>(() => FLOW_COLORS.map((c: FlowColor) => ({ label: t(`flow.colors.${c}`), color: c, type: 'checkbox' as const, checked: c === color.value, slot: 'color' as const, onSelect: () => (color.value = c) }) as unknown as DropdownMenuItem))
</script>

<template>
  <UDropdownMenu :items="items" :modal="false" :content="{ align: 'start' }">
    <UButton color="neutral" variant="outline" class="size-9 shrink-0 justify-center" :disabled="disabled" :aria-label="label"><span class="size-4 rounded-full" :style="{ background: flowColor(color) }" aria-hidden="true" /></UButton>
    <template #color-leading="{ item }"><span class="my-0.5 size-4 rounded-full" :style="{ background: flowColor(String((item as { color?: string }).color)) }" aria-hidden="true" /></template>
  </UDropdownMenu>
</template>
