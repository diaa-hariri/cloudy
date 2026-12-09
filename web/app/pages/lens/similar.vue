<script setup lang="ts">
// Similar photos moved into Utilities › Duplicates (similar shots); old links land there.
definePageMeta({ layout: 'app' })
await navigateTo({ path: '/lens/utilities/duplicates', query: { level: 'similar' } }, { replace: true })
</script>

<template>
  <div />
</template>
