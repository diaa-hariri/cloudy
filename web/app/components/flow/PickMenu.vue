<script setup lang="ts">
import type { DropdownMenuItem } from '@nuxt/ui'

// One line of the task editor: what it is, what is chosen, and the choices in a menu. Without choices it only tells.
defineProps<{ label: string; value: string; icon: string; items?: DropdownMenuItem[] | DropdownMenuItem[][] }>()
const LINE = 'flex min-h-11 w-full items-center gap-2.5 rounded-xl px-2.5 text-start text-[14.5px]'
</script>

<template>
  <UDropdownMenu v-if="items" :items="items" :modal="false" :content="{ align: 'end' }" :ui="{ content: 'min-w-52 max-w-72 max-h-80 overflow-y-auto' }">
    <button type="button" :class="LINE" class="hover:bg-(--ui-bg-elevated) data-[state=open]:bg-(--ui-bg-elevated)">
      <UIcon :name="icon" class="size-4.5 shrink-0 text-(--ui-text-muted)" /><span class="shrink-0 text-(--ui-text-muted)">{{ label }}</span>
      <span class="min-w-0 flex-1 truncate text-end font-medium text-(--ui-text-highlighted)"><bdi>{{ value }}</bdi></span><UIcon name="i-lucide-chevron-down" class="size-4 shrink-0 text-(--ui-text-muted)" />
    </button>
  </UDropdownMenu>
  <p v-else :class="LINE"><UIcon :name="icon" class="size-4.5 shrink-0 text-(--ui-text-muted)" /><span class="shrink-0 text-(--ui-text-muted)">{{ label }}</span><span class="min-w-0 flex-1 truncate text-end font-medium text-(--ui-text-highlighted)"><bdi>{{ value }}</bdi></span></p>
</template>
