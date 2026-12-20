<script setup lang="ts">
import type { Person } from '~/utils/types'

// Initials of a Cloudy account (design 05: dark tones so white initials keep their contrast). The colour
// follows the account id, so a person keeps theirs on every screen and device.
const props = defineProps<{ person: Person | null | undefined; size?: 'xs' | 'sm' | 'md' }>()
const TONES = ['#3F51DC', '#0A7563', '#A9520A', '#A8255A', '#5B3FC4', '#1F6E8C', '#7A5A00', '#B0302E']
const tone = computed(() => {
  const id = props.person?.id || ''
  let h = 0
  for (const c of id) h = (h * 31 + c.charCodeAt(0)) >>> 0
  return TONES[h % TONES.length]
})
const cls = computed(() => ({ xs: 'size-5 text-[9px]', sm: 'size-7 text-[11px]', md: 'size-9 text-[13px]' })[props.size || 'sm'])
</script>

<template>
  <span
    v-if="person"
    class="inline-flex shrink-0 items-center justify-center rounded-full font-semibold text-white ring-2 ring-(--ui-bg)"
    :class="cls"
    :style="{ background: tone }"
    :title="person.name"
  ><span aria-hidden="true">{{ person.initials }}</span><span class="sr-only">{{ person.name }}</span></span>
</template>
