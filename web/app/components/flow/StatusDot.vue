<script setup lang="ts">
// A status's colour: a ring while the work is open, a disc with a tick once it is completed.
const props = defineProps<{ id: string }>()
const { statusMap } = useFlow()
const color = computed(() => flowColor(statusMap.value.get(props.id)?.color))
</script>

<template>
  <span class="inline-flex size-3 shrink-0 items-center justify-center rounded-full border-[3px]" :style="{ borderColor: color, background: id === 'done' ? color : undefined }" aria-hidden="true" />
</template>
