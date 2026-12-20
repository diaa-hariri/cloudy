<script setup lang="ts">
import type { LensDupItem } from '~/utils/types'

// Full-screen comparison of up to four copies side by side with synchronised zoom and panning: the
// same point of the picture stays under the same place in every pane, whatever the copies' resolutions.
// Zoomed photos load their original when the browser can show it (HEIC and RAW keep the 1920 px preview).
// Wheel or pinch to zoom, drag to pan, double-click for 1:1 detail; keys: + − 0, arrows, 1–9 keep or
// trash, Escape closes.
const props = defineProps<{ items: LensDupItem[]; keep: Record<string, boolean>; start: string }>()
const emit = defineEmits<{ close: []; set: [id: string, keep: boolean] }>()
const lens = useLens()
const f = useFormat()
const { t } = useI18n()

const MAX = 4
function initial() {
  const ids = props.items.map((a) => a.id)
  if (ids.length <= MAX) return ids
  const rec = props.items.find((a) => a.recommended)?.id
  return [...new Set([props.start, ...(rec ? [rec] : []), ...ids])].slice(0, 2)
}
const shown = ref<string[]>(initial())
const panes = computed(() => shown.value.map((id) => props.items.find((a) => a.id === id)).filter(Boolean) as LensDupItem[])
function toggleShown(id: string) {
  if (shown.value.includes(id)) {
    if (shown.value.length > 1) shown.value = shown.value.filter((x) => x !== id)
  } else if (shown.value.length < MAX) shown.value = [...shown.value, id]
  else shown.value = [...shown.value.slice(1), id]
}

// View state shared by every pane: zoom and the picture point (0..1) at the pane's centre.
const scale = ref(1)
const cx = ref(0.5)
const cy = ref(0.5)
const box = ref({ w: 600, h: 400 })
const grid = ref<HTMLElement>()
let ro: ResizeObserver | null = null
onMounted(() => {
  ro = new ResizeObserver(() => {
    const pane = grid.value?.querySelector<HTMLElement>('[data-pane]')
    if (pane) box.value = { w: pane.clientWidth, h: pane.clientHeight }
  })
  if (grid.value) ro.observe(grid.value)
})
onBeforeUnmount(() => ro?.disconnect())
watch(panes, () => nextTick(() => {
  const pane = grid.value?.querySelector<HTMLElement>('[data-pane]')
  if (pane) box.value = { w: pane.clientWidth, h: pane.clientHeight }
}))

function fit(a: LensDupItem) {
  const aspect = a.width && a.height ? a.width / a.height : 4 / 3
  const { w, h } = box.value
  return w / h > aspect ? { w: h * aspect, h } : { w, h: w / aspect }
}
// The first pane bounds the panning; copies of one picture share its proportions.
function clamp() {
  const a = panes.value[0]
  if (!a) return
  const size = fit(a)
  const W = size.w * scale.value
  const H = size.h * scale.value
  cx.value = W <= box.value.w ? 0.5 : Math.min(1 - box.value.w / 2 / W, Math.max(box.value.w / 2 / W, cx.value))
  cy.value = H <= box.value.h ? 0.5 : Math.min(1 - box.value.h / 2 / H, Math.max(box.value.h / 2 / H, cy.value))
}
function style(a: LensDupItem) {
  const size = fit(a)
  const W = size.w * scale.value
  const H = size.h * scale.value
  return {
    width: `${W}px`,
    height: `${H}px`,
    transform: `translate(${box.value.w / 2 - cx.value * W}px, ${box.value.h / 2 - cy.value * H}px)`,
  }
}
function zoomAt(next: number, px?: number, py?: number) {
  const a = panes.value[0]
  next = Math.min(16, Math.max(1, next))
  if (!a) return
  const size = fit(a)
  const ox = (px ?? box.value.w / 2) - box.value.w / 2
  const oy = (py ?? box.value.h / 2) - box.value.h / 2
  // Keep the picture point under the pointer where it is.
  const u = cx.value + ox / (size.w * scale.value)
  const v = cy.value + oy / (size.h * scale.value)
  scale.value = next
  cx.value = u - ox / (size.w * next)
  cy.value = v - oy / (size.h * next)
  clamp()
}
function reset() {
  scale.value = 1
  cx.value = 0.5
  cy.value = 0.5
}
function onWheel(e: WheelEvent) {
  e.preventDefault()
  const r = (e.currentTarget as HTMLElement).getBoundingClientRect()
  zoomAt(scale.value * Math.exp(-e.deltaY * 0.0022), e.clientX - r.left, e.clientY - r.top)
}
// Pointer: drag to pan, two fingers to pinch.
const pointers = new Map<number, { x: number; y: number }>()
let pinch = 0
function onDown(e: PointerEvent) {
  ;(e.currentTarget as HTMLElement).setPointerCapture(e.pointerId)
  pointers.set(e.pointerId, { x: e.clientX, y: e.clientY })
  if (pointers.size === 2) {
    const [p, q] = [...pointers.values()]
    pinch = Math.hypot(p!.x - q!.x, p!.y - q!.y)
  }
}
function onMove(e: PointerEvent) {
  const prev = pointers.get(e.pointerId)
  if (!prev) return
  pointers.set(e.pointerId, { x: e.clientX, y: e.clientY })
  const a = panes.value[0]
  if (!a) return
  if (pointers.size === 2 && pinch) {
    const [p, q] = [...pointers.values()]
    const d = Math.hypot(p!.x - q!.x, p!.y - q!.y)
    const r = (e.currentTarget as HTMLElement).getBoundingClientRect()
    zoomAt(scale.value * (d / pinch), (p!.x + q!.x) / 2 - r.left, (p!.y + q!.y) / 2 - r.top)
    pinch = d
    return
  }
  const size = fit(a)
  cx.value -= (e.clientX - prev.x) / (size.w * scale.value)
  cy.value -= (e.clientY - prev.y) / (size.h * scale.value)
  clamp()
}
function onUp(e: PointerEvent) {
  pointers.delete(e.pointerId)
  if (pointers.size < 2) pinch = 0
}
function onDouble(e: MouseEvent, a: LensDupItem) {
  const r = (e.currentTarget as HTMLElement).getBoundingClientRect()
  // 1:1: one image pixel per screen pixel for this copy, or back to fit.
  const full = a.width ? Math.max(1.5, a.width / fit(a).w / (window.devicePixelRatio || 1)) : 3
  zoomAt(scale.value > 1.05 ? 1 : full, e.clientX - r.left, e.clientY - r.top)
}

const displayable = /^image\/(jpeg|png|webp|gif|avif)$/
const src = (a: LensDupItem) =>
  a.kind === 'photo' && scale.value > 1.4 && displayable.test(a.content_type) ? lens.originalUrl(a.id) : a.preview || a.thumb || ''

function onKey(e: KeyboardEvent) {
  if ((e.target as HTMLElement)?.closest('input, textarea')) return
  const step = 0.08 / scale.value
  const rtl = document.documentElement.dir === 'rtl'
  if (e.key === 'Escape') emit('close')
  else if (e.key === '+' || e.key === '=') zoomAt(scale.value * 1.4)
  else if (e.key === '-' || e.key === '_') zoomAt(scale.value / 1.4)
  else if (e.key === '0') reset()
  else if (e.key === 'ArrowLeft') (cx.value += rtl ? step : -step, clamp())
  else if (e.key === 'ArrowRight') (cx.value += rtl ? -step : step, clamp())
  else if (e.key === 'ArrowUp') (cy.value -= step, clamp())
  else if (e.key === 'ArrowDown') (cy.value += step, clamp())
  else if (/^[1-9]$/.test(e.key)) {
    const a = props.items[Number(e.key) - 1]
    if (a) emit('set', a.id, !props.keep[a.id])
  } else return
  e.preventDefault()
  e.stopPropagation()
}
onMounted(() => window.addEventListener('keydown', onKey, true))
onBeforeUnmount(() => window.removeEventListener('keydown', onKey, true))
const percent = computed(() => Math.round(scale.value * 100))
</script>

<template>
  <UModal :open="true" fullscreen :close="false" :title="t('lens.dupes.compareTitle')" :ui="{ content: 'bg-stratus-950 text-white', header: 'hidden', body: 'p-0 sm:p-0 flex h-full flex-col' }" @update:open="(v: boolean) => !v && emit('close')">
    <template #body>
      <header class="flex flex-wrap items-center gap-2 px-3 py-2">
        <UButton icon="i-lucide-arrow-left" color="neutral" variant="ghost" class="text-white hover:bg-white/10 rtl:rotate-180" :aria-label="$t('common.close')" @click="emit('close')" />
        <h2 class="me-auto text-sm font-medium">{{ $t('lens.dupes.compareTitle') }}</h2>
        <div v-if="items.length > 1" class="flex max-w-full gap-1 overflow-x-auto" role="group" :aria-label="$t('lens.dupes.compareWhich')">
          <button
            v-for="(a, i) in items"
            :key="a.id"
            type="button"
            class="relative size-10 shrink-0 overflow-hidden rounded-md ring-2 outline-none focus-visible:ring-white"
            :class="shown.includes(a.id) ? 'ring-(--ui-primary)' : 'ring-transparent opacity-60 hover:opacity-100'"
            :aria-pressed="shown.includes(a.id)"
            :aria-label="$t('lens.dupes.itemLabel', { n: i + 1, name: a.filename })"
            @click="toggleShown(a.id)"
          >
            <img v-if="a.thumb" :src="a.thumb" alt="" class="size-full object-cover">
            <span class="absolute start-0.5 top-0.5 rounded bg-black/60 px-1 text-[10px] font-semibold">{{ i + 1 }}</span>
          </button>
        </div>
        <div class="flex items-center gap-1 rounded-lg bg-white/10 p-0.5">
          <UButton icon="i-lucide-zoom-out" size="sm" color="neutral" variant="ghost" class="text-white hover:bg-white/10" :aria-label="$t('lens.dupes.zoomOut')" :disabled="scale <= 1" @click="zoomAt(scale / 1.4)" />
          <button type="button" class="min-w-14 rounded px-1 text-xs tabular-nums hover:bg-white/10" :aria-label="$t('lens.dupes.zoomReset')" @click="reset">{{ percent }} %</button>
          <UButton icon="i-lucide-zoom-in" size="sm" color="neutral" variant="ghost" class="text-white hover:bg-white/10" :aria-label="$t('lens.dupes.zoomIn')" :disabled="scale >= 16" @click="zoomAt(scale * 1.4)" />
        </div>
      </header>
      <div ref="grid" class="grid min-h-0 flex-1 gap-1 px-1 pb-1" :class="panes.length === 1 ? 'grid-cols-1' : panes.length === 2 ? 'grid-rows-2 md:grid-cols-2 md:grid-rows-1' : panes.length === 3 ? 'grid-cols-1 grid-rows-3 md:grid-cols-3 md:grid-rows-1' : 'grid-cols-2 grid-rows-2 xl:grid-cols-4 xl:grid-rows-1'">
        <section v-for="a in panes" :key="a.id" class="flex min-h-0 min-w-0 flex-col overflow-hidden rounded-lg bg-black/40" :aria-label="a.filename">
          <div
            data-pane
            class="relative min-h-0 flex-1 touch-none select-none overflow-hidden"
            :class="scale > 1 ? 'cursor-grab active:cursor-grabbing' : 'cursor-zoom-in'"
            @wheel="onWheel"
            @pointerdown="onDown"
            @pointermove="onMove"
            @pointerup="onUp"
            @pointercancel="onUp"
            @dblclick="onDouble($event, a)"
          >
            <img :src="src(a)" :alt="a.filename" draggable="false" class="absolute left-0 top-0 max-w-none will-change-transform" :style="style(a)">
          </div>
          <footer class="flex flex-wrap items-center gap-x-3 gap-y-1 px-3 py-2 text-xs">
            <span class="grid size-5 place-items-center rounded bg-white/15 font-semibold tabular-nums">{{ items.indexOf(a) + 1 }}</span>
            <span class="min-w-0 max-w-[16rem] truncate font-medium"><bdi>{{ a.filename }}</bdi></span>
            <span class="tabular-nums text-white/65">{{ a.width }} × {{ a.height }} · {{ f.bytes(a.size) }}</span>
            <UBadge v-if="a.recommended" color="primary" variant="solid" size="sm">{{ $t('lens.dupes.recommended') }}</UBadge>
            <div class="ms-auto inline-flex rounded-md bg-white/10 p-0.5" role="radiogroup" :aria-label="$t('lens.dupes.decisionFor', { name: a.filename })">
              <button type="button" role="radio" :aria-checked="keep[a.id]" class="rounded px-2 py-0.5 font-medium" :class="keep[a.id] ? 'bg-(--ui-success) text-white' : 'text-white/70 hover:text-white'" @click="emit('set', a.id, true)">{{ $t('lens.dupes.keep') }}</button>
              <button type="button" role="radio" :aria-checked="!keep[a.id]" class="rounded px-2 py-0.5 font-medium" :class="!keep[a.id] ? 'bg-(--ui-error) text-white' : 'text-white/70 hover:text-white'" @click="emit('set', a.id, false)">{{ $t('lens.dupes.trash') }}</button>
            </div>
          </footer>
        </section>
      </div>
      <p class="px-3 pb-2 text-center text-[11px] text-white/55">{{ $t('lens.dupes.compareHint') }}</p>
    </template>
  </UModal>
</template>
