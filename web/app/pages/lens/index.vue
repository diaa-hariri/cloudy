<script setup lang="ts">
definePageMeta({ layout: 'app' })
const { t } = useI18n()
useHead({ title: () => `${t('lens.nav.photos')} · ${t('apps.lens.name')}` })
</script>

<template>
  <LensGate>
    <LensLibrary view="timeline" :title="$t('lens.nav.photos')">
      <template #header><LensMemories /></template>
    </LensLibrary>
  </LensGate>
</template>
