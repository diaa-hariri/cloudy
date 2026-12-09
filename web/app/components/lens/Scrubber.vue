<script setup lang="ts">
import type { Ref } from 'vue'

// The month column beside a chronological gallery (design 10: "la colonne des mois", a glass card fixed at
// the window's end, 150 px from the top). It is fixed to the window, not to the gallery, so the page header
// and Memories above the gallery never push it out of view: the whole range is visible from the first paint.
// When every month fits, it is the design's list: each year, then its months, one row each. A larger library
// switches to Immich's proportional bar: each month as tall as it is in the gallery, years and month dots
// placed where they do not crowd each other, the month under the pointer in a tooltip. In both, a click goes
// to a month, dragging scrubs, and the current month is marked. On touch screens it is a handle to drag,
// shown when the page opens and while the gallery scrolls. Keyboard: ↑/↓ month, Page Up/Down year, Home/End.
export interface ScrubberMonth {
  month: string // YYYY-MM
  top: number // in gallery pixels
  height: number
  count: number
}
const props = defineProps<{
  months: ScrubberMonth[] // newest first
  total: number // gallery height
  // Gallery pixels at the top of the viewport, and whether the gallery is scrolling (refs, read here only).
  live: { position: Ref<number>; scrolling: Ref<boolean> }
  touch: boolean
  controls: string // id of the gallery
}>()
const emit = defineEmits<{ seek: [y: number]; seekMonth: [month: string]; drag: [active: boolean] }>()
const { locale } = useI18n()

const PAD = 8 // card padding, top and bottom
const ROW = 26 // a month row (design: 26 px buttons)
const YEAR = 22 // a year line in the list
const MIN_LABEL = 18 // proportional bar: room a year label needs
const MIN_DOT = 9 // and a month dot
const frame = ref<HTMLElement>() // the fixed box: the room the column may use
const bar = ref<HTMLElement>()
const room = ref(400)
let ro: ResizeObserver | null = null
onMounted(() => {
  ro = new ResizeObserver(() => (room.value = frame.value?.clientHeight ?? 400))
  if (frame.value) ro.observe(frame.value)
})
onBeforeUnmount(() => ro?.disconnect())

// The list's height when every month has its row and every year its line.
const years = computed(() => new Set(props.months.map((m) => m.month.slice(0, 4))).size)
const listHeight = computed(() => PAD * 2 + props.months.length * ROW + years.value * YEAR)
const list = computed(() => !props.touch && listHeight.value <= room.value)
const height = computed(() => (list.value ? listHeight.value : room.value))

// Segments of the bar and the gallery pixels they stand for: a year line stands for the start of its
// newest month; a month row (list) or band (proportional) for the whole month. Every position and pointer
// conversion goes through them, so both layouts scrub, click and follow the gallery the same way.
interface Segment { month: string; year: boolean; barTop: number; barH: number; top: number; height: number }
const segments = computed<Segment[]>(() => {
  const out: Segment[] = []
  if (list.value) {
    let y = PAD
    let last = ''
    for (const m of props.months) {
      const year = m.month.slice(0, 4)
      if (year !== last) {
        out.push({ month: m.month, year: true, barTop: y, barH: YEAR, top: m.top, height: 0 })
        y += YEAR
        last = year
      }
      out.push({ month: m.month, year: false, barTop: y, barH: ROW, top: m.top, height: m.height })
      y += ROW
    }
  } else {
    const scale = props.total > 0 ? Math.max(1, height.value - PAD * 2) / props.total : 0
    for (const m of props.months) out.push({ month: m.month, year: false, barTop: PAD + m.top * scale, barH: m.height * scale, top: m.top, height: m.height })
  }
  return out
})
const bands = computed(() => segments.value.filter((s) => !s.year))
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
function segmentAt(barY: number) {
  return last(segments.value, (s) => s.barTop <= barY)
}
function toGallery(barY: number) {
  const s = segmentAt(barY)
  if (!s) return 0
  return Math.min(props.total, s.top + (s.height ? Math.min(1, Math.max(0, (barY - s.barTop) / s.barH)) : 0) * s.height)
}

const fmt = (opts: Intl.DateTimeFormatOptions) => new Intl.DateTimeFormat(locale.value, { ...opts, timeZone: 'UTC' })
const longFormat = computed(() => fmt({ month: 'long', year: 'numeric' }))
const shortFormat = computed(() => fmt({ month: 'short', year: 'numeric' }))
const monthFormat = computed(() => fmt({ month: 'short' }))
const date = (m: string) => new Date(`${m}-01T00:00:00Z`)
const monthLabel = (m: string, long = false) => (long ? longFormat.value : shortFormat.value).format(date(m))
const monthName = (m: string) => monthFormat.value.format(date(m))

// Proportional bar: labels from the oldest month up; a year is labelled at its oldest month when there is
// room since the previous label, dots likewise for months.
const marks = computed(() => {
  if (list.value) return []
  const out: { month: string; y: number; label: string | null; dot: boolean }[] = []
  let sinceLabel = Infinity
  let sinceDot = Infinity
  let lastYear = ''
  const b = bands.value
  for (let i = b.length - 1; i >= 0; i--) {
    const s = b[i]!
    const year = s.month.slice(0, 4)
    let label: string | null = null
    if (year !== lastYear && sinceLabel > MIN_LABEL) {
      label = year
      lastYear = year
      sinceLabel = 0
    }
    const dot = s.barH > 3 && sinceDot > MIN_DOT
    if (dot) sinceDot = 0
    out.push({ month: s.month, y: s.barTop + s.barH, label, dot })
    sinceLabel += s.barH
    sinceDot += s.barH
  }
  return out
})

const monthAt = (y: number) => last(props.months, (m) => m.top <= y)
const position = computed(() => props.live.position.value)
const scrolling = computed(() => props.live.scrolling.value)
// The current month is the one at the top of the window; at the end of the page (where the oldest months
// can no longer reach the top) it is the last one. A month chosen here stays marked while the gallery
// settles on it (its title may stop below the top near the end), until the page is scrolled again.
const atEnd = computed(() => position.value > 0 && window.scrollY + window.innerHeight >= document.documentElement.scrollHeight - 2)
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
const indicator = computed(() => toBar(atEnd.value ? props.total : position.value))

// Pointer: pressing goes to the month under it (the start of that month in the list), dragging scrubs;
// hovering the proportional bar shows the month (touch, pen and mouse alike).
const hoverY = ref<number | null>(null)
const dragging = ref(false)
const hoverSegment = computed(() => (hoverY.value === null ? null : segmentAt(hoverY.value)))
const hoverMonth = computed(() => (hoverY.value === null ? null : monthAt(toGallery(hoverY.value))))
let raf = 0
function localY(e: PointerEvent) {
  const r = bar.value!.getBoundingClientRect()
  return Math.min(r.height - PAD, Math.max(PAD, e.clientY - r.top))
}
function seekTo(y: number, start = false) {
  cancelAnimationFrame(raf)
  if (start) {
    // A press goes there at once (in the list, to the start of the month under the pointer); only the
    // moves of a drag are gathered per frame.
    const s = list.value ? segmentAt(y) : null
    choose(s ? s.month : monthAt(toGallery(y))?.month)
    emit('seek', s ? s.top : toGallery(y))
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
  bar.value?.releasePointerCapture(e.pointerId)
  if (e.pointerType !== 'mouse') hoverY.value = null
}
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

// Touch: the handle shows when the page opens (so the control is found), then while the gallery scrolls.
const hint = ref(true)
let hintTimer: ReturnType<typeof setTimeout> | undefined
onMounted(() => (hintTimer = setTimeout(() => (hint.value = false), 2500)))
onBeforeUnmount(() => clearTimeout(hintTimer))
const visible = computed(() => !props.touch || hint.value || scrolling.value || dragging.value)
// One decimal: in a library of tens of thousands of items a whole per cent is several screens.
const percent = computed(() => (props.total ? Math.round((position.value / props.total) * 1000) / 10 : 0))
</script>

<template>
  <!-- The room the column may use: below the page's title line on desktop (design: 150 px from the top),
       below the top bar on touch screens, above the phone tab bar. -->
  <!-- In the gallery layer (app.vue): outside the animated page, whose fade-in would make `fixed`
       relative to the page, and inside the isolated app root, so dialogs and the viewer stay above it. -->
  <Teleport to="#cloudy-gallery-layer" defer>
  <div
    ref="frame"
    class="pointer-events-none fixed z-20 flex flex-col"
    :class="
      touch
        ? 'end-0 top-[calc(var(--cloudy-topbar,76px)+8px)] bottom-[calc(84px+env(safe-area-inset-bottom))] w-6 sm:bottom-4'
        : 'end-0 top-[calc(var(--cloudy-topbar,76px)+74px)] bottom-[calc(84px+env(safe-area-inset-bottom))] w-[70px] sm:bottom-4'
    "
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
      class="group/scrubber pointer-events-auto relative shrink-0 touch-none select-none outline-none transition-opacity duration-300 focus-visible:ring-2 focus-visible:ring-(--ui-primary)"
      :class="[
        touch ? 'h-full w-6' : 'w-full cursor-pointer',
        visible ? 'opacity-100' : 'pointer-events-none! opacity-0',
      ]"
      :style="touch ? undefined : { height: `${height}px` }"
      @pointerdown="onDown"
      @pointermove="onMove"
      @pointerup="onUp"
      @pointercancel="onUp"
      @pointerleave="onLeave"
      @keydown="onKey"
    >
      <!-- The design's card, 10 px from the window's edge; the column itself reaches the edge, so throwing the
           pointer to the edge of the screen finds it. -->
      <div v-if="!touch" class="absolute inset-y-0 end-2.5 w-15 rounded-[14px] border border-(--ui-border) bg-(--cloudy-glass) shadow-[0_8px_24px_-12px_var(--cloudy-shadow)] backdrop-blur-md">
      <!-- Design list, centred: years (Cloudy accent, bold, same size as months), then their months; the current month is
           marked, the one under the pointer lit. -->
      <template v-if="list">
        <template v-for="s in segments" :key="(s.year ? 'y' : 'm') + s.month">
          <span
            v-if="s.year"
            class="pointer-events-none absolute inset-x-0 flex items-end justify-center pb-0.5 text-[12.5px] font-bold leading-none text-(--cloudy-accent) tabular-nums"
            :style="{ top: `${s.barTop}px`, height: `${s.barH}px` }"
          >{{ s.month.slice(0, 4) }}</span>
          <span
            v-else
            class="pointer-events-none absolute inset-x-1 flex items-center justify-center rounded-lg text-[12.5px] font-semibold capitalize transition-colors duration-150"
            :class="
              current?.month === s.month
                ? 'bg-(--ui-text-highlighted) text-(--ui-bg)'
                : hoverSegment === s
                  ? 'bg-(--ui-bg-elevated) text-(--ui-text-highlighted)'
                  : 'text-(--ui-text-toned)'
            "
            :style="{ top: `${s.barTop}px`, height: `${s.barH}px` }"
          >{{ monthName(s.month) }}</span>
        </template>
      </template>
      <!-- Proportional bar (larger libraries): years and month dots, the current position, the month under
           the pointer and, while the gallery scrolls, the current month. -->
      <template v-else>
        <LensScrubberMarks :marks="marks" />
        <span class="pointer-events-none absolute end-0 top-0 h-0.5 w-11 rounded-s-full bg-(--ui-text-highlighted) will-change-transform" :style="{ transform: `translateY(${indicator - 1}px)` }">
          <Transition enter-active-class="transition-opacity duration-200" leave-active-class="transition-opacity duration-300" enter-from-class="opacity-0" leave-to-class="opacity-0">
            <span
              v-if="scrolling && hoverY === null && current"
              class="absolute end-0 bottom-1 whitespace-nowrap rounded-lg bg-(--ui-text-highlighted) px-2 py-1 text-xs font-semibold text-(--ui-bg) shadow-md"
            >{{ monthLabel(current.month) }}</span>
          </Transition>
        </span>
        <span
          v-if="hoverY !== null && hoverMonth"
          class="pointer-events-none absolute end-full z-10 me-2 -translate-y-1/2 whitespace-nowrap rounded-lg bg-(--ui-text-highlighted) px-2.5 py-1 text-sm font-semibold text-(--ui-bg) shadow-md"
          :style="{ top: `${hoverY}px` }"
        >{{ monthLabel(hoverMonth.month) }}</span>
      </template>
      </div>
      <!-- Touch: a handle to drag, with the month beside it -->
      <template v-if="touch">
        <span
          class="absolute end-0 flex h-11 w-6 -translate-y-1/2 flex-col items-center justify-center rounded-s-full bg-(--ui-primary) text-white shadow-md"
          :style="{ top: `${Math.max(22, dragging && hoverY !== null ? hoverY : indicator)}px` }"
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
