<script setup lang="ts">
import { intlLocale } from '~~/i18n/plurals'
import { firstBelow, firstStartingBelow, justify, ratioOf } from '~/utils/justified'
import type { LensAsset } from '~/utils/types'
import type { RangePreview } from '~/composables/useRangePreview'

// A justified gallery without dates (search results by relevance, places in view, largest files): the
// same rows as the timeline, in the given order, rendered only near the viewport. It follows the page's
// scroll, or that of `container` when it lives in a scrolling panel. `near-end` asks for more items.
const props = withDefaults(
  defineProps<{
    items: LensAsset[]
    selected?: Set<string>
    selectable?: boolean
    container?: HTMLElement | null
    rowHeight?: number
    label: string
    itemLabel?: (a: LensAsset) => string
    range?: RangePreview | null
  }>(),
  { selected: () => new Set<string>(), selectable: true, container: null, rowHeight: 0, itemLabel: undefined, range: null },
)
const emit = defineEmits<{ open: [asset: LensAsset]; toggle: [asset: LensAsset, range: boolean]; nearEnd: [] }>()
defineSlots<{ default?: (p: { asset: LensAsset; width: number; height: number }) => unknown }>()
const { locale, t } = useI18n()
const density = useGalleryDensity()

const SPACING = 2
const EXPAND = 600
const root = ref<HTMLElement>()
const width = ref(0)
const top = ref(0) // the scroll position, relative to the grid's top
const viewport = ref(800)

function measure() {
  if (!root.value) return
  width.value = root.value.clientWidth
  const r = root.value.getBoundingClientRect()
  if (props.container) {
    const c = props.container.getBoundingClientRect()
    top.value = c.top - r.top
    viewport.value = props.container.clientHeight
  } else {
    top.value = -r.top
    viewport.value = window.innerHeight
  }
}
let frame = 0
const onScroll = () => {
  if (frame) return
  frame = requestAnimationFrame(() => {
    frame = 0
    measure()
  })
}
let ro: ResizeObserver | null = null
let roFrame = 0
function attach(target: HTMLElement | Window) {
  target.addEventListener('scroll', onScroll, { passive: true })
  return () => target.removeEventListener('scroll', onScroll)
}
let detach = () => {}
onMounted(() => {
  measure()
  // Measured in the next frame: the grid sets its own height, so measuring inside the callback loops.
  ro = new ResizeObserver(() => {
    cancelAnimationFrame(roFrame)
    roFrame = requestAnimationFrame(measure)
  })
  if (root.value) ro.observe(root.value)
  window.addEventListener('resize', measure)
  watch(
    () => props.container,
    (c) => {
      detach()
      detach = attach(c ?? window)
      measure()
    },
    { immediate: true },
  )
})
onBeforeUnmount(() => {
  ro?.disconnect()
  cancelAnimationFrame(roFrame)
  detach()
  window.removeEventListener('resize', measure)
  cancelAnimationFrame(frame)
})

const row = computed(() => props.rowHeight || density.rowHeight(width.value))
const layout = computed(() => justify(Float32Array.from(props.items, ratioOf), { rowWidth: width.value, rowHeight: row.value, spacing: SPACING }))
const windowTop = computed(() => Math.floor(top.value / 200) * 200) // re-render every 200 px, not every frame
const tiles = computed(() => {
  const b = layout.value.boxes
  const first = firstBelow(b, windowTop.value - EXPAND)
  const last = firstStartingBelow(b, windowTop.value + 200 + viewport.value + EXPAND)
  const out: { asset: LensAsset; x: number; y: number; w: number; h: number }[] = []
  for (let i = first; i < last; i++) out.push({ asset: props.items[i]!, x: b[i * 4 + 1]!, y: b[i * 4]!, w: b[i * 4 + 2]!, h: b[i * 4 + 3]! })
  return out
})
watch(
  () => top.value + viewport.value > layout.value.height - viewport.value && props.items.length > 0,
  (near) => near && emit('nearEnd'),
)
const selecting = computed(() => props.selected.size > 0)
const describe = (a: LensAsset) =>
  props.itemLabel?.(a) ??
  `${a.kind === 'video' ? t('lens.video') : t('lens.photo')}, ${new Intl.DateTimeFormat(intlLocale(locale.value), { dateStyle: 'medium' }).format(new Date(a.taken_at.includes('T') ? a.taken_at : a.taken_at.replace(' ', 'T')))}`
</script>

<template>
  <div ref="root" data-gallery role="list" :aria-label="label" class="relative w-full" :style="{ height: `${layout.height}px` }">
    <div
      v-for="tile in tiles"
      :key="tile.asset.id"
      role="listitem"
      class="absolute"
      :style="{ insetInlineStart: `${tile.x}px`, top: `${tile.y}px`, width: `${tile.w}px`, height: `${tile.h}px` }"
    >
      <LensTile
        :asset="tile.asset"
        :width="tile.w"
        :height="tile.h"
        :selected="selected.has(tile.asset.id)"
        :selecting="selecting"
        :label="describe(tile.asset)"
        :selectable="selectable"
        :preview="range?.state(tile.asset.id)"
        :endpoint="range?.endpoint(tile.asset.id)"
        @open="emit('open', tile.asset)"
        @toggle="(range: boolean) => emit('toggle', tile.asset, range)"
      >
        <slot :asset="tile.asset" :width="tile.w" :height="tile.h" />
      </LensTile>
    </div>
  </div>
</template>
