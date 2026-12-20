<script setup lang="ts">
definePageMeta({ layout: 'app' })
const { t } = useI18n()
useHead({ title: () => `${t('lens.nav.favorites')} · ${t('apps.lens.name')}` })
</script>

<template>
  <LensGate><LensLibrary view="favorites" :title="$t('lens.nav.favorites')" /></LensGate>
</template>
