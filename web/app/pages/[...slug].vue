<script setup lang="ts">
// Any path without a page: not found, with the way home.
definePageMeta({ layout: 'auth', guest: true })
const { t } = useI18n()
useHead({ title: () => t('pending.notFound') })
</script>

<template>
  <div class="text-center">
    <UIcon name="i-lucide-map-pin-off" class="size-8 text-(--ui-text-muted)" />
    <h1 class="mt-4 text-2xl font-semibold text-(--ui-text-highlighted)">{{ $t('pending.notFound') }}</h1>
    <p class="mt-2 text-sm text-(--ui-text-muted)">{{ $t('pending.notFoundBody') }}</p>
    <UButton to="/" block size="lg" class="mt-6">{{ $t('pending.home') }}</UButton>
  </div>
</template>
