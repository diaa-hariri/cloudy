<script setup lang="ts">
definePageMeta({ layout: 'app' })
const route = useRoute()
</script>

<template>
  <DriveGate><DriveBrowser mode="folder" :folder-id="String(route.params.id)" /></DriveGate>
</template>
