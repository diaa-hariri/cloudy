<script setup lang="ts">
definePageMeta({ layout: 'app' })
const { t } = useI18n()
useHead({ title: () => `${t('lens.nav.archive')} · ${t('apps.lens.name')}` })
</script>

<template>
  <LensGate><LensLibrary view="archive" :title="$t('lens.nav.archive')" /></LensGate>
</template>
