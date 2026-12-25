<script setup lang="ts">
// The application-level empty state shared by Lens, Drive, Basket, Agenda, Tempo and Flow: the app's own logo, a heading
// and a sentence, centred in the content area (Basket's layout is the reference). Contextual empty states (a folder,
// a search, an album, a filter) keep their own icons and do not use this.
defineProps<{ app: 'lens' | 'drive' | 'basket' | 'agenda' | 'tempo' | 'flow'; title: string; body?: string }>()
</script>

<template>
  <section class="app-empty mx-auto flex w-full max-w-md flex-col items-center gap-4 py-12 text-center">
    <img :src="`/brand/${app}.svg`" alt="" width="72" height="72" class="size-18 shrink-0" draggable="false">
    <h2 class="font-title text-xl font-semibold text-balance text-(--ui-text-highlighted)">{{ title }}</h2>
    <p v-if="body" class="text-pretty text-(--ui-text-muted)">{{ body }}</p>
    <slot />
  </section>
</template>
