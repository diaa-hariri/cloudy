<script setup lang="ts">
import type { Person } from '~/utils/types'

// The people a task is given to, or the members of a project, together: at most three faces, then how many more.
const props = defineProps<{ people: Person[]; label?: string }>()
const { t } = useI18n()
const shown = computed(() => (props.people.length > 4 ? props.people.slice(0, 3) : props.people))
const names = computed(() => props.people.map((p) => (p.me ? t('flow.me') : p.name || p.initials)).join(', '))
</script>

<template>
  <span class="inline-flex shrink-0 items-center" :title="names">
    <span class="sr-only">{{ label ?? $t('flow.assignedTo') }} {{ names }}</span>
    <span class="flex items-center" aria-hidden="true">
      <CollabAvatar v-for="p in shown" :key="p.id" :person="p" size="xs" />
      <span v-if="people.length > shown.length" class="flex h-5 min-w-5 items-center justify-center rounded-full bg-(--ui-bg-accented) px-1 text-[10px] font-semibold text-(--ui-text-highlighted) ring-2 ring-(--ui-bg)"><bdi>+{{ people.length - shown.length }}</bdi></span>
    </span>
  </span>
</template>
