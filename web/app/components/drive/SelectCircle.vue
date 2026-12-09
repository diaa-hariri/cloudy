<script setup lang="ts">
// The selection circle on a Drive card (design 54): shown on hover and focus, and on every card while
// something is selected.
defineProps<{ on: boolean; visible: boolean; label: string }>()
defineEmits<{ toggle: [] }>()
</script>

<template>
  <button
    type="button"
    role="checkbox"
    :aria-checked="on"
    :aria-label="label"
    class="absolute start-4 top-4 grid size-6 place-items-center rounded-full border-2 border-white shadow transition-opacity focus-visible:opacity-100"
    :class="[on ? 'bg-(--ui-primary) opacity-100' : 'bg-black/25 group-hover:opacity-100 group-focus-within:opacity-100', on || visible ? 'opacity-100' : 'opacity-0']"
    @click.stop="$emit('toggle')"
  >
    <UIcon v-if="on" name="i-lucide-check" class="size-3.5 text-(--ui-text-inverted)" />
  </button>
</template>
