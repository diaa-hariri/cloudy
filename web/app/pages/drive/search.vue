<script setup lang="ts">
definePageMeta({ layout: 'app' })
const route = useRoute()
</script>

<template>
  <DriveGate><DriveBrowser mode="search" :query="String(route.query.q || '')" /></DriveGate>
</template>
