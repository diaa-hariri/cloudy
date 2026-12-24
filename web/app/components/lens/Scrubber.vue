<script setup lang="ts">
import type { Ref } from 'vue'

// The timeline beside a chronological gallery: a ruler fixed to the window's end, from just under the top bar
// to the bottom of the window, so the whole range is visible from the first paint and the page header and
// Memories never push it out of view. Each month gets a stretch of the ruler about as long as it is in the
// gallery (as in Immich and Google Photos), blended with an equal share per year, so decades of sparse years
// stay reachable, and, when every month fits, an equal share per month, so a small library reads as a list of
// months. Years: a tick each and a label where the year starts, chosen by rank (the newest year, then
// decades, fives, even years) so labels never crowd. Months: their name where it fits, a short tick
// otherwise. The accent thumb on the track is the stretch of the gallery in the window; the current year
// (and month, when named) is marked. Hovering shows the month under the pointer in a bubble, which follows the
// thumb while the gallery scrolls. A click goes there (on a label, to the start of that year or month),
// dragging scrubs. On phones it is a handle to drag, shown when the page opens and while the gallery
// scrolls. Keyboard: ↑/↓ month, Page Up/Down year, Home/End.
export interface ScrubberMonth {
  month: string // YYYY-MM
  top: number // in gallery pixels
  height: number
  count: number
}
const props = defineProps<{
  months: ScrubberMonth[] // newest first
  total: number // gallery height
  // Gallery pixels at the top of the viewport, whether the gallery is scrolling, and whether it is at its end
  // (refs, read here only).
  live: { position: Ref<number>; scrolling: Ref<boolean>; atEnd: Ref<boolean> }
  touch: boolean
  controls: string // id of the gallery
}>()
const emit = defineEmits<{ seek: [y: number]; seekMonth: [month: string]; drag: [active: boolean] }>()
const { locale } = useI18n()

const PAD = 10 // ruler padding, top and bottom
const YEAR_FLOOR = 12 // room every year keeps (as far as the height allows)
const MONTH_FLOOR = 20 // room every month keeps when they all fit: then each can be named
const LABEL_H = 14 // a label's line
const YEAR_GAP = 8 // at least this much between two year labels
const MONTH_GAP = 4 // and between a month label and any other
const TICK_GAP = 4 // between two year ticks
const MONTH_TICK_GAP = 7 // between two month ticks
const frame = ref<HTMLElement>() // the fixed box: the room the ruler may use
const bar = ref<HTMLElement>()
const height = ref(600)
let ro: ResizeObserver | null = null
onMounted(() => {
  ro = new ResizeObserver(() => (height.value = frame.value?.clientHeight ?? 600))
  if (frame.value) ro.observe(frame.value)
})
onBeforeUnmount(() => ro?.disconnect())

// Each month's stretch of the ruler and the gallery pixels it stands for. Its share blends its part of the
// gallery with an equal part of its year and, when every month fits, of the months: still monotonic, so
// pointer and gallery positions convert exactly both ways. Computed only when the layout changes.
interface Band { month: string; barTop: number; barH: number; top: number; height: number }
const bands = computed<Band[]>(() => {
  const out: Band[] = []
  const avail = Math.max(1, height.value - PAD * 2)
  const byYear = new Map<string, ScrubberMonth[]>()
  for (const m of props.months) {
    const y = m.month.slice(0, 4)
    if (!byYear.has(y)) byYear.set(y, [])
    byYear.get(y)!.push(m)
  }
  const n = byYear.size
  const count = props.months.length
  const perMonth = count * MONTH_FLOOR <= avail * 0.7 ? Math.min(0.6, (count * MONTH_FLOOR) / avail) : 0
  const perYear = props.total > 0 ? Math.min(0.4, (YEAR_FLOOR * n) / avail) : 1 - perMonth
  const proportional = props.total > 0 ? Math.max(0, 1 - perMonth - perYear) : 0
  let y = PAD
  for (const ms of byYear.values()) {
    for (const m of ms) {
      const share = (proportional * m.height) / Math.max(1, props.total) + perYear / (n * ms.length) + perMonth / count
      const h = share * avail
      out.push({ month: m.month, barTop: y, barH: h, top: m.top, height: m.height })
      y += h
    }
  }
  return out
})
function last<T>(items: T[], ok: (item: T) => boolean) {
  // The last item for which `ok` holds, in a list where it holds for a prefix.
  let lo = 0
  let hi = items.length - 1
  while (lo < hi) {
    const mid = (lo + hi + 1) >> 1
    if (ok(items[mid]!)) lo = mid
    else hi = mid - 1
  }
  return items[lo]
}
function toBar(y: number) {
  const s = last(bands.value, (b) => b.top <= y)
  if (!s) return PAD
  return s.barTop + (s.height ? Math.min(1, Math.max(0, (y - s.top) / s.height)) : 0) * s.barH
}
function toGallery(barY: number) {
  const s = last(bands.value, (b) => b.barTop <= barY)
  if (!s) return 0
  return Math.min(props.total, s.top + (s.height ? Math.min(1, Math.max(0, (barY - s.barTop) / s.barH)) : 0) * s.height)
}

const fmt = (opts: Intl.DateTimeFormatOptions) => new Intl.DateTimeFormat(locale.value, { ...opts, timeZone: 'UTC' })
const longFormat = computed(() => fmt({ month: 'long', year: 'numeric' }))
const shortFormat = computed(() => fmt({ month: 'short', year: 'numeric' }))
const monthFormat = computed(() => fmt({ month: 'short' }))
const date = (m: string) => new Date(`${m}-01T00:00:00Z`)
const monthLabel = (m: string, long = false) => (long ? longFormat.value : shortFormat.value).format(date(m))

// Marks: year labels by rank wherever they keep YEAR_GAP from each other, then month names wherever they keep
// MONTH_GAP from every label; a tick for every year (as far as TICK_GAP allows) and for the other months.
export interface RulerLabel { key: string; month: string; text: string; y: number; top: number; year: boolean }
const marks = computed(() => {
  const h = height.value
  const clampTop = (y: number) => Math.min(h - PAD - LABEL_H, Math.max(PAD - 4, y - LABEL_H / 2))
  const years: { year: string; month: string; y: number; size: number; rank: number; months: number }[] = []
  for (const s of bands.value) {
    const year = s.month.slice(0, 4)
    const prev = years.at(-1)
    if (prev?.year === year) prev.size += s.barH
    else {
      const n = Number(year)
      const rank = years.length === 0 ? 0 : n % 10 === 0 ? 2 : n % 5 === 0 ? 3 : n % 2 === 0 ? 4 : 5
      years.push({ year, month: s.month, y: s.barTop, size: s.barH, rank, months: 0 })
    }
    years.at(-1)!.months++
  }
  // A year with room for two labels is named before the decades: it holds a large part of the library.
  for (const c of years) if (c.rank > 1 && c.size >= 2 * (LABEL_H + YEAR_GAP)) c.rank = 1
  const labels: RulerLabel[] = []
  const free = (top: number, gap: number) => labels.every((l) => Math.abs(l.top - top) >= LABEL_H + gap)
  for (const c of [...years].sort((a, b) => a.rank - b.rank || b.size - a.size)) {
    const top = clampTop(c.y)
    if (free(top, YEAR_GAP)) labels.push({ key: `y${c.year}`, month: c.month, text: c.year, y: c.y, top, year: true })
  }
  // Months are named a whole year at a time, where every one of them fits: never a scattered few.
  const starts = new Set(years.map((c) => c.month))
  const short = monthFormat.value
  const byYear = new Map(years.map((c) => [c.year, c]))
  let pending: RulerLabel[] = []
  let ok = true
  const flush = () => {
    if (ok) labels.push(...pending)
    pending = []
    ok = true
  }
  let year = ''
  for (const s of bands.value) {
    const y = s.month.slice(0, 4)
    if (y !== year) {
      flush()
      year = y
      const c = byYear.get(y)!
      ok = c.months > 1 && c.size / c.months >= LABEL_H + MONTH_GAP && labels.some((l) => l.month === c.month)
    }
    if (!ok || starts.has(s.month)) continue
    const top = clampTop(s.barTop)
    const lbl = { key: `m${s.month}`, month: s.month, text: short.format(date(s.month)), y: s.barTop, top, year: false }
    if (free(top, MONTH_GAP) && pending.every((l) => Math.abs(l.top - top) >= LABEL_H + MONTH_GAP)) pending.push(lbl)
    else ok = false
  }
  flush()
  labels.sort((a, b) => a.top - b.top)
  const named = new Set(labels.map((l) => l.month))
  const yearTicks: { year: string; y: number }[] = []
  let lastTick = -Infinity
  for (const c of years) {
    if (!named.has(c.month) && c.y - lastTick < TICK_GAP) continue
    yearTicks.push({ year: c.year, y: c.y })
    lastTick = c.y
  }
  const monthTicks: number[] = []
  let lastMonth = -Infinity
  for (const s of bands.value) {
    if (starts.has(s.month)) {
      lastMonth = s.barTop
      continue
    }
    if (named.has(s.month) || (s.barTop - lastMonth >= MONTH_TICK_GAP && s.barH > 2)) {
      monthTicks.push(s.barTop)
      lastMonth = s.barTop
    }
  }
  return { labels, yearTicks, monthTicks }
})
// A press or hover on a label means that year or month, from its start (the ruler only: the phone handle
// draws no labels).
function labelAt(y: number) {
  if (props.touch) return undefined
  return marks.value.labels.find((l) => y >= l.top - 2 && y <= l.top + LABEL_H + 2)
}

const monthAt = (y: number) => last(props.months, (m) => m.top <= y)
const position = computed(() => props.live.position.value)
const scrolling = computed(() => props.live.scrolling.value)
// The current month is the one at the top of the window; at the end of the page (where the oldest months
// can no longer reach the top) it is the last one. A month chosen here stays marked while the gallery
// settles on it (its title may stop below the top near the end), until the page is scrolled again.
const atEnd = computed(() => props.live.atEnd.value)
const chosen = ref<{ month: string; at: number } | null>(null)
watch(position, () => {
  if (chosen.value && performance.now() - chosen.value.at > 700) chosen.value = null
})
function choose(month: string | undefined) {
  if (month) chosen.value = { month, at: performance.now() }
}
const current = computed(() => {
  const pick = chosen.value && props.months.find((m) => m.month === chosen.value!.month)
  return pick || (atEnd.value ? props.months.at(-1) : monthAt(position.value))
})
const currentYear = computed(() => current.value?.month.slice(0, 4) ?? '')
// The stretch of the gallery in the window: the thumb on the track.
const windowH = ref(typeof window === 'undefined' ? 800 : window.innerHeight)
const onResize = () => (windowH.value = window.innerHeight)
onMounted(() => window.addEventListener('resize', onResize, { passive: true }))
onBeforeUnmount(() => window.removeEventListener('resize', onResize))

// Pointer: pressing goes to the point under it (on a label, to the start of that year or month), dragging
// scrubs; hovering shows the month under the pointer (touch, pen and mouse alike).
const hoverY = ref<number | null>(null)
const dragging = ref(false)
const hoverMonth = computed(() => {
  if (hoverY.value === null) return null
  const l = dragging.value ? null : labelAt(hoverY.value)
  return l ? props.months.find((m) => m.month === l.month) : monthAt(toGallery(hoverY.value))
})
const thumb = computed(() => {
  // While dragging, the thumb follows the pointer at once; the gallery catches up on the next frame.
  const top = dragging.value && hoverY.value !== null ? hoverY.value : toBar(position.value)
  const bottom = toBar(Math.min(props.total, (dragging.value ? toGallery(top) : position.value) + windowH.value))
  return { top, height: Math.max(16, bottom - top) }
})
// The phone handle: at the end of the page it reaches the bottom.
const handle = computed(() => (dragging.value && hoverY.value !== null ? hoverY.value : toBar(atEnd.value ? props.total : position.value)))
// The month bubble: under the pointer while hovering or dragging, at the thumb while the gallery scrolls.
const bubble = computed(() => {
  if (props.touch) return null
  if (hoverY.value !== null && hoverMonth.value) return { y: hoverY.value, month: hoverMonth.value.month }
  if (scrolling.value && current.value) return { y: thumb.value.top, month: current.value.month }
  return null
})
const bubbleY = computed(() => (bubble.value ? Math.min(height.value - 16, Math.max(16, bubble.value.y)) : 0))
let raf = 0
function localY(e: PointerEvent) {
  const r = bar.value!.getBoundingClientRect()
  return Math.min(r.height - PAD, Math.max(PAD, e.clientY - r.top))
}
function seekTo(y: number, start = false) {
  cancelAnimationFrame(raf)
  if (start) {
    // A press goes there at once; only the moves of a drag are gathered per frame.
    const l = labelAt(y)
    const at = l ? props.months.find((m) => m.month === l.month) : null
    choose(at ? at.month : monthAt(toGallery(y))?.month)
    emit('seek', at ? at.top : toGallery(y))
    return
  }
  chosen.value = null
  raf = requestAnimationFrame(() => emit('seek', toGallery(y)))
}
function onDown(e: PointerEvent) {
  if (e.button !== 0) return
  bar.value?.setPointerCapture(e.pointerId)
  dragging.value = true
  emit('drag', true)
  hoverY.value = localY(e)
  seekTo(hoverY.value, true)
  e.preventDefault()
}
function onMove(e: PointerEvent) {
  if (!bar.value) return
  hoverY.value = localY(e)
  if (dragging.value) seekTo(hoverY.value)
}
function onUp(e: PointerEvent) {
  if (!dragging.value) return
  dragging.value = false
  emit('drag', false)
  if (bar.value?.hasPointerCapture(e.pointerId)) bar.value.releasePointerCapture(e.pointerId)
  if (e.pointerType !== 'mouse') hoverY.value = null
}
// A drag always ends for the gallery too, which loads nothing while one lasts: also when the system takes the
// pointer away without a pointerup, and when the ruler goes (a viewer opens).
onBeforeUnmount(() => dragging.value && emit('drag', false))
function onLeave(e: PointerEvent) {
  if (!dragging.value && e.pointerType === 'mouse') hoverY.value = null
}

function onKey(e: KeyboardEvent) {
  const list = props.months
  const i = list.findIndex((m) => m.month === current.value?.month)
  let target: ScrubberMonth | undefined
  if (e.key === 'ArrowDown') target = list[i + 1]
  else if (e.key === 'ArrowUp') target = list[Math.max(0, i - 1)]
  else if (e.key === 'Home') target = list[0]
  else if (e.key === 'End') target = list.at(-1)
  else if (e.key === 'PageDown' || e.key === 'PageUp') {
    // The gallery is newest first: Page Down goes to the next older year, Page Up to the start of this
    // year, then of the next newer one.
    const yearOf = (m: ScrubberMonth) => m.month.slice(0, 4)
    const y = list[i] ? yearOf(list[i]!) : ''
    if (e.key === 'PageDown') target = list.slice(i + 1).find((m) => yearOf(m) !== y)
    else {
      const start = list.findIndex((m) => yearOf(m) === y)
      const newer = start > 0 ? yearOf(list[start - 1]!) : null
      target = start < i ? list[start] : newer ? list.find((m) => yearOf(m) === newer) : list[0]
    }
  } else return
  e.preventDefault()
  if (!target) return
  choose(target.month)
  emit('seekMonth', target.month)
}

// Phones: the handle shows when the page opens (so the control is found), then while the gallery scrolls.
const hint = ref(true)
let hintTimer: ReturnType<typeof setTimeout> | undefined
onMounted(() => (hintTimer = setTimeout(() => (hint.value = false), 2500)))
onBeforeUnmount(() => clearTimeout(hintTimer))
const visible = computed(() => !props.touch || hint.value || scrolling.value || dragging.value)
// One decimal: in a library of tens of thousands of items a whole per cent is several screens.
const percent = computed(() => (props.total ? Math.round((position.value / props.total) * 1000) / 10 : 0))
</script>

<template>
  <!-- The room the ruler may use: from just under the top bar to the bottom of the window (above the phone tab
       bar). In the gallery layer (app.vue): outside the animated page, whose fade-in would make `fixed`
       relative to the page, and inside the isolated app root, so dialogs and the viewer stay above it. -->
  <Teleport to="#cloudy-gallery-layer" defer>
  <div
    ref="frame"
    class="pointer-events-none fixed end-0 top-[calc(var(--cloudy-topbar,76px)+12px)] bottom-[calc(84px+env(safe-area-inset-bottom))] z-20 flex flex-col sm:bottom-3"
    :class="touch ? 'w-6' : 'w-[76px]'"
  >
    <div
      ref="bar"
      role="scrollbar"
      tabindex="0"
      aria-orientation="vertical"
      :aria-controls="controls"
      :aria-valuenow="percent"
      aria-valuemin="0"
      aria-valuemax="100"
      :aria-valuetext="current ? monthLabel(current.month, true) : ''"
      :aria-label="$t('lens.scrubber.label')"
      class="group/scrubber pointer-events-auto relative h-full w-full touch-none select-none rounded-[14px] outline-none transition-opacity duration-300 focus-visible:ring-2 focus-visible:ring-(--ui-primary)"
      :class="[touch ? '' : 'cursor-pointer', visible ? 'opacity-100' : 'pointer-events-none! opacity-0']"
      @pointerdown="onDown"
      @pointermove="onMove"
      @pointerup="onUp"
      @pointercancel="onUp"
      @lostpointercapture="onUp"
      @pointerleave="onLeave"
      @keydown="onKey"
    >
      <template v-if="!touch">
        <!-- Glass behind the ruler while it is used (hover, drag, keyboard); at rest only the ruler shows. -->
        <span
          class="pointer-events-none absolute inset-y-0 end-1.5 start-0 rounded-[14px] border border-(--ui-border) bg-(--cloudy-glass) opacity-0 shadow-[0_8px_24px_-12px_var(--cloudy-shadow)] backdrop-blur-md transition-opacity duration-150 group-hover/scrubber:opacity-100 group-focus-visible/scrubber:opacity-100"
          :class="dragging ? 'opacity-100' : ''"
        />
        <!-- The track, its marks (redrawn only when the layout or the current month changes) and the thumb. -->
        <span class="pointer-events-none absolute inset-y-2 end-[17px] w-px rounded-full bg-(--ui-border-accented)" />
        <LensScrubberMarks :labels="marks.labels" :year-ticks="marks.yearTicks" :month-ticks="marks.monthTicks" :current-year="currentYear" :current-month="current?.month ?? ''" />
        <span
          class="pointer-events-none absolute end-[15px] top-0 w-[5px] rounded-full bg-(--cloudy-accent) shadow-[0_0_0_2px_var(--ui-bg)] will-change-transform"
          :style="{ transform: `translateY(${thumb.top}px)`, height: `${thumb.height}px` }"
        />
        <!-- The month bubble, beside the ruler -->
        <Transition enter-active-class="transition-opacity duration-100" leave-active-class="transition-opacity duration-300" enter-from-class="opacity-0" leave-to-class="opacity-0">
          <span
            v-if="bubble"
            class="pointer-events-none absolute end-full top-0 z-10 me-1.5 -mt-4 flex h-8 items-center whitespace-nowrap rounded-full bg-(--ui-text-highlighted) px-3.5 text-[13px] font-semibold text-(--ui-bg) tabular-nums shadow-[0_8px_20px_-6px_var(--cloudy-shadow)] will-change-transform"
            :style="{ transform: `translateY(${bubbleY}px)` }"
          >{{ monthLabel(bubble.month, true) }}</span>
        </Transition>
      </template>
      <!-- Phones: a handle to drag, with the month beside it -->
      <template v-else>
        <span
          class="absolute end-0 flex h-11 w-6 -translate-y-1/2 flex-col items-center justify-center rounded-s-full bg-(--ui-primary) text-white shadow-md"
          :style="{ top: `${Math.max(22, handle)}px` }"
        >
          <UIcon name="i-lucide-chevron-up" class="-mb-1 size-3.5" />
          <UIcon name="i-lucide-chevron-down" class="size-3.5" />
          <span v-if="(scrolling || dragging) && (current || hoverMonth)" class="absolute end-8 whitespace-nowrap rounded-full bg-(--ui-primary) px-3 py-1.5 text-sm font-semibold shadow-md">
            {{ monthLabel((dragging && hoverMonth ? hoverMonth : current)!.month) }}
          </span>
        </span>
      </template>
    </div>
  </div>
  </Teleport>
</template>
