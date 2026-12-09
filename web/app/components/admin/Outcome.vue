<script setup lang="ts">
defineProps<{ outcome: 'success' | 'failure' | 'denied' }>()
</script>

<template>
  <UIcon
    :name="outcome === 'success' ? 'i-lucide-circle-check' : outcome === 'denied' ? 'i-lucide-ban' : 'i-lucide-circle-x'"
    class="size-4 shrink-0"
    :class="outcome === 'success' ? 'text-(--ui-success)' : outcome === 'denied' ? 'text-(--ui-warning)' : 'text-(--ui-error)'"
    :aria-label="$t(`admin.audit.outcomes.${outcome}`)"
  />
</template>
