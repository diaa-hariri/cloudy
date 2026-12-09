<script setup lang="ts">
// Storage belongs to the whole account and moved to Cloudy's own space (/storage); old links still work.
definePageMeta({ redirect: (to) => ({ path: '/storage', query: to.query, hash: to.hash }) })
</script>

<template>
  <div />
</template>
