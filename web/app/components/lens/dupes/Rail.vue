<script setup lang="ts">
import type { LensDupGroupSummary } from '~/utils/types'

// The list of groups beside the review: a few thumbnails, the count, what the recommendation would
// free, and a checkbox for reviewing several groups at once. Only rows near the viewport are rendered,
// so a library with thousands of groups scrolls as smoothly as one with ten.
const props = defineProps<{ groups: LensDupGroupSummary[]; current: string | null; selected: Set<string> }>()
const emit = defineEmits<{ open: [id: string]; toggle: [id: string] }>()
const f = useFormat()

const ROW = 76
const scroller = ref<HTMLElement>()
const top = ref(0)
const height = ref(600)
let ro: ResizeObserver | null = null
onMounted(() => {
  ro = new ResizeObserver(() => (height.value = scroller.value?.clientHeight ?? 600))
  if (scroller.value) ro.observe(scroller.value)
})
onBeforeUnmount(() => ro?.disconnect())
const first = computed(() => Math.max(0, Math.floor(top.value / ROW) - 6))
const last = computed(() => Math.min(props.groups.length, Math.ceil((top.value + height.value) / ROW) + 6))
const rows = computed(() => props.groups.slice(first.value, last.value).map((g, i) => ({ g, i: first.value + i })))

// Keep the current group in view as the review moves on.
watch(
  () => props.current,
  (id) => {
    const i = props.groups.findIndex((g) => g.id === id)
    const el = scroller.value
    if (i < 0 || !el) return
    if (i * ROW < el.scrollTop || (i + 1) * ROW > el.scrollTop + el.clientHeight) el.scrollTo({ top: Math.max(0, i * ROW - el.clientHeight / 3) })
  },
)
</script>

<template>
  <div ref="scroller" class="min-h-0 flex-1 overflow-y-auto overscroll-contain" @scroll.passive="top = ($event.target as HTMLElement).scrollTop">
    <ul class="relative" :style="{ height: `${groups.length * ROW}px` }" :aria-label="$t('lens.dupes.groupList')">
      <li v-for="{ g, i } in rows" :key="g.id" class="absolute inset-x-0 px-1.5" :style="{ top: `${i * ROW}px`, height: `${ROW}px` }">
        <div
          class="flex h-[70px] items-center gap-2 rounded-lg ps-1.5 pe-2 transition-colors"
          :class="g.id === current ? 'bg-(--ui-primary)/10 ring-1 ring-(--ui-primary)/40' : 'hover:bg-(--ui-bg-elevated)'"
        >
          <UCheckbox :model-value="selected.has(g.id)" :aria-label="$t('lens.dupes.selectGroup', { n: i + 1 })" @update:model-value="emit('toggle', g.id)" />
          <button type="button" class="flex min-w-0 flex-1 items-center gap-2.5 text-start outline-none focus-visible:rounded-md focus-visible:ring-2 focus-visible:ring-(--ui-primary)" :aria-current="g.id === current ? 'true' : undefined" @click="emit('open', g.id)">
            <span class="relative h-12 w-14 shrink-0">
              <img
                v-for="(src, k) in g.thumbs.slice(0, 3).reverse()"
                :key="k"
                :src="src || undefined"
                alt=""
                loading="lazy"
                class="absolute size-10 rounded-md bg-(--ui-bg-elevated) object-cover ring-2 ring-(--ui-bg)"
                :style="{ insetInlineStart: `${(Math.min(3, g.thumbs.length) - 1 - k) * 7}px`, top: `${(Math.min(3, g.thumbs.length) - 1 - k) * 4}px` }"
              >
            </span>
            <span class="min-w-0 flex-1">
              <span class="block truncate text-sm font-medium text-(--ui-text-highlighted)">
                {{ $t(g.kinds.includes('video') && !g.kinds.includes('photo') ? 'lens.dupes.videosCount' : 'lens.dupes.itemsCount', { count: g.count }) }}
              </span>
              <span class="block truncate text-xs text-(--ui-text-muted)">{{ f.date(g.taken_at, false) }}</span>
              <span v-if="g.reclaimable" class="block truncate text-xs tabular-nums text-(--ui-text-toned)">{{ $t('lens.dupes.frees', { size: f.bytes(g.reclaimable) }) }}</span>
            </span>
            <UBadge v-if="g.state === 'skipped'" color="neutral" variant="soft" size="sm" icon="i-lucide-clock">{{ $t('lens.dupes.later') }}</UBadge>
          </button>
        </div>
      </li>
    </ul>
  </div>
</template>
