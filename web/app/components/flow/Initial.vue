<script setup lang="ts">
import type { FlowColor } from '~/utils/types'

defineProps<{ name: string; color: FlowColor; size?: 'sm' | 'lg' }>()
</script>

<template>
  <span class="flow-initial" :class="[color, size === 'lg' ? 'size-11 rounded-2xl text-lg' : 'size-5 rounded-md text-[11px]']" aria-hidden="true">{{ [...name.trim()][0]?.toUpperCase() }}</span>
</template>
