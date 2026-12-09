<script setup lang="ts">
// Paths reserved for later milestones (link pages, administration) say so; anything else is a 404.
definePageMeta({ layout: 'auth', guest: true })
const route = useRoute()
const { t } = useI18n()
const planned = computed(() => /^\/(oauth)(\/|$)/.test(route.path))
useHead({ title: () => (planned.value ? t('pending.title') : t('pending.notFound')) })
</script>

<template>
  <div class="text-center">
    <UIcon :name="planned ? 'i-lucide-construction' : 'i-lucide-map-pin-off'" class="size-8 text-(--ui-text-muted)" />
    <h1 class="mt-4 text-2xl font-semibold text-(--ui-text-highlighted)">{{ planned ? $t('pending.title') : $t('pending.notFound') }}</h1>
    <p class="mt-2 text-sm text-(--ui-text-muted)">{{ planned ? $t('pending.body') : $t('pending.notFoundBody') }}</p>
    <UButton to="/" block size="lg" class="mt-6">{{ $t('pending.home') }}</UButton>
  </div>
</template>
