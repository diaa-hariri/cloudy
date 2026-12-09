<script setup lang="ts">
// Full-width card; forms inside keep a readable line length unless `wide` (lists, tables).
defineProps<{ title: string; description?: string; wide?: boolean }>()
</script>

<template>
  <section class="rounded-[20px] border border-(--ui-border) bg-(--ui-bg) p-6 shadow-[0_8px_22px_var(--cloudy-shadow)]">
    <h2 class="font-title text-lg font-semibold tracking-[-0.01em] text-(--ui-text-highlighted)">{{ title }}</h2>
    <p v-if="description" class="mt-1 max-w-3xl text-sm text-(--ui-text-dimmed)">{{ description }}</p>
    <div class="mt-5" :class="wide ? '' : 'max-w-2xl'">
      <slot />
    </div>
  </section>
</template>
