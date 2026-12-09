<script setup lang="ts">
definePageMeta({ layout: 'app' })
const { t } = useI18n()
useHead({ title: () => `${t('lens.nav.trash')} · Lens` })
</script>

<template>
  <LensGate><LensLibrary view="trash" :title="$t('lens.nav.trash')" /></LensGate>
</template>
