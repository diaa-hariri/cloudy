<script setup lang="ts">
import { renderSVG } from 'uqr'

// Rendered locally: the otpauth secret never leaves the browser for a QR service.
const props = defineProps<{ value: string; label: string }>()
const svg = computed(() => renderSVG(props.value, { border: 2, pixelSize: 6, whiteColor: '#ffffff', blackColor: '#14213d' }))
</script>

<template>
  <!-- eslint-disable-next-line vue/no-v-html -- SVG generated locally from the value, no user markup -->
  <div role="img" :aria-label="label" class="inline-block overflow-hidden rounded-lg bg-white p-2 ring-1 ring-(--ui-border) [&_svg]:size-44" v-html="svg" />
</template>
