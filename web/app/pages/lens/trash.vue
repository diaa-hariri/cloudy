<script setup lang="ts">
definePageMeta({ layout: 'app' })
const { t } = useI18n()
useHead({ title: () => `${t('lens.nav.trash')} · ${t('apps.lens.name')}` })
</script>

<template>
  <LensGate><LensLibrary view="trash" :title="$t('lens.nav.trash')" /></LensGate>
</template>
