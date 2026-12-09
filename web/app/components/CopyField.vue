<script setup lang="ts">
// A read-only value with a copy button (single-use links shown once to an administrator).
const props = defineProps<{ value: string; label?: string }>()
const copied = ref(false)
async function copy() {
  await navigator.clipboard.writeText(props.value)
  copied.value = true
  setTimeout(() => (copied.value = false), 2000)
}
</script>

<template>
  <div class="flex items-center gap-2">
    <UInput :model-value="value" readonly class="flex-1 font-mono" :aria-label="label" @focus="($event.target as HTMLInputElement).select()" />
    <UButton :icon="copied ? 'i-lucide-copy-check' : 'i-lucide-copy'" color="neutral" variant="outline" :aria-label="$t('admin.copy')" @click="copy" />
  </div>
</template>
