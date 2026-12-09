<script setup lang="ts">
import type { RangePreview } from '~/composables/useRangePreview'
import type { ScrubberMonth } from '~/components/lens/Scrubber.vue'
import { firstBelow, firstStartingBelow, justify, ratioOf, type Justified } from '~/utils/justified'
import type { LensAsset, LensBucket } from '~/utils/types'

// The chronological gallery (as in Immich): items grouped by day, each day a justified layout (rows that
// fill the width, pictures in their own proportions, 6 px apart on wider screens and 2 px on phones, as in
// designs 10 and 05-web-mobile), small days side by side, each month under its own heading. The whole
// height comes from the month counts, so the page and the scrubber exist before any month is loaded;
// a month not loaded yet is estimated from its count, loaded when it comes near, and laid out for real.
// Only items within half a screen of the viewport are in the DOM. When a month above the viewport
// changes height (loaded, resized), the scroll position is corrected so nothing on screen moves.
const props = defineProps<{
  buckets: LensBucket[]
  months: Record<string, LensAsset[] | undefined>
  selected: Set<string>
  dateField?: 'taken_at' | 'trashed_at'
  range?: RangePreview | null
}>()
const emit = defineEmits<{
  need: [month: string]
  open: [asset: LensAsset]
  toggle: [asset: LensAsset, range: boolean]
  toggleMany: [ids: string[]]
}>()
const { locale, t } = useI18n()
const density = useGalleryDensity()
const id = useId()

const SPACING_WIDE = 6
const SPACING_PHONE = 2
const EXPAND = 600 // pixels above and below the viewport that are rendered
const root = ref<HTMLElement>()
const width = ref(0)
const offset = ref(0) // page offset of the gallery's top edge
// The sticky top bar covers the window's first pixels: positions are read from its lower edge, so a month
// chosen in the scrubber shows its title below the bar and the current month is the first one visible.
const under = ref(0)
const start = computed(() => offset.value - under.value) // scroll position where the gallery meets the bar
// The scroll position changes on every frame: the gallery only reacts when its drawn window moves a step
// (windowTop); the scrubber has its own signal. Everything else reads the plain number.
let scrollYRaw = 0
const scrollY = shallowRef(0) // for the scrubber only
const viewport = ref(800)
const coarse = ref(false)

function measure() {
  if (!root.value) return
  width.value = root.value.clientWidth
  offset.value = root.value.getBoundingClientRect().top + window.scrollY
  under.value = parseFloat(getComputedStyle(root.value).getPropertyValue('--cloudy-topbar')) || 0
  viewport.value = window.innerHeight
}

const phone = computed(() => width.value < 640)
const rowHeight = computed(() => density.rowHeight(width.value))
const HEADER = computed(() => (phone.value ? 36 : 44))
const MONTH_HEADER = computed(() => (phone.value ? 48 : 64))
const DAY_GAP = computed(() => (phone.value ? 8 : 20))
const SPACING_REF = computed(() => (phone.value ? SPACING_PHONE : SPACING_WIDE))

// --- layout ------------------------------------------------------------------------------------------
interface Day {
  key: string
  label: string
  meta: string // "9 items · Algarve" (design 10)
  items: LensAsset[]
  ids: string[]
  layout: Justified
  top: number // within the month
  start: number // inline start within the row
}
interface Month {
  month: string
  count: number
  top: number
  height: number
  days: Day[] | null // null: not loaded, height estimated
}

const field = computed(() => props.dateField ?? 'taken_at')
const toDate = (v: string) => new Date(v.includes('T') ? v : v.replace(' ', 'T'))
const dayKey = (v: string) => {
  const d = toDate(v)
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`
}
const todayKey = ref(dayKey(new Date().toISOString()))
function dayLabel(key: string) {
  if (key === todayKey.value) return t('lens.day.today')
  const y = new Date()
  y.setDate(y.getDate() - 1)
  if (key === dayKey(y.toISOString())) return t('lens.day.yesterday')
  const [yy, mm, dd] = key.split('-').map(Number)
  const date = new Date(yy!, mm! - 1, dd!)
  return new Intl.DateTimeFormat(locale.value, {
    weekday: 'short',
    day: 'numeric',
    month: 'short',
    year: yy === new Date().getFullYear() ? undefined : 'numeric',
  }).format(date)
}

// The day line's note: the item count and the place most of them were taken.
function dayMeta(items: LensAsset[]) {
  const n = t('lens.itemsCount', items.length)
  const tally = new Map<string, number>()
  for (const a of items) if (a.place) tally.set(a.place, (tally.get(a.place) ?? 0) + 1)
  let place = ''
  let best = 0
  for (const [p, c] of tally) if (c > best) [place, best] = [p, c]
  return place ? t('lens.dayMeta', { count: n, place }) : n
}
const monthFormat = computed(() => new Intl.DateTimeFormat(locale.value, { month: 'long', year: 'numeric' }))
function monthLabel(month: string) {
  const [y, m] = month.split('-').map(Number)
  const text = monthFormat.value.format(new Date(y!, (m ?? 1) - 1, 1))
  return text.charAt(0).toLocaleUpperCase(locale.value) + text.slice(1)
}

// A loaded month's days, laid out for the current width and row height (cached per month).
const cache = new Map<string, { items: LensAsset[]; width: number; row: number; field: string; days: Day[]; height: number }>()
function layoutMonth(month: string, items: LensAsset[]) {
  const hit = cache.get(month)
  if (hit && hit.items === items && hit.width === width.value && hit.row === rowHeight.value && hit.field === field.value) return hit
  const groups: { key: string; items: LensAsset[] }[] = []
  for (const a of items) {
    const key = dayKey(a[field.value] ?? a.taken_at)
    const last = groups.at(-1)
    if (last?.key === key) last.items.push(a)
    else groups.push({ key, items: [a] })
  }
  const days: Day[] = []
  const spacing = SPACING_REF.value
  let y = MONTH_HEADER.value
  let x = 0
  let rowTall = 0
  for (const g of groups) {
    const layout = justify(Float32Array.from(g.items, ratioOf), { rowWidth: width.value, rowHeight: rowHeight.value, spacing })
    const need = layout.width + (x > 0 ? DAY_GAP.value : 0)
    if (x > 0 && x + need > width.value) {
      y += rowTall
      x = 0
      rowTall = 0
    }
    const start = x > 0 ? x + DAY_GAP.value : 0
    days.push({ key: g.key, label: dayLabel(g.key), meta: dayMeta(g.items), items: g.items, ids: g.items.map((a) => a.id), layout, top: y, start })
    x = start + layout.width
    rowTall = Math.max(rowTall, HEADER.value + layout.height + spacing)
  }
  const result = { items, width: width.value, row: rowHeight.value, field: field.value, days, height: y + rowTall + DAY_GAP.value }
  cache.set(month, result)
  return result
}
// The skeleton of a month not loaded yet: rows of three tiles of different widths (alternating per row) at
// the gallery's row height, spacing and corners, drawn as a repeating mask over one element.
const skeleton = computed(() => {
  const h = rowHeight.value
  const g = SPACING_REF.value
  const r = phone.value ? 0 : 8
  const ws = [Math.round(h * 1.5), Math.round(h * 0.75), Math.round(h * 1.33)]
  const total = ws[0]! + ws[1]! + ws[2]! + 3 * g
  const row = (y: number, order: number[]) => {
    let x = 0
    return order.map((i) => {
      const rect = `<rect x='${x}' y='${y}' width='${ws[i]}' height='${h}' rx='${r}'/>`
      x += ws[i]! + g
      return rect
    }).join('')
  }
  const svg = `<svg xmlns='http://www.w3.org/2000/svg' width='${total}' height='${2 * (h + g)}'>${row(0, [0, 1, 2])}${row(h + g, [2, 0, 1])}</svg>`
  const image = `url("data:image/svg+xml,${encodeURIComponent(svg)}")`
  const size = `${total}px ${2 * (h + g)}px`
  return { maskImage: image, WebkitMaskImage: image, maskSize: size, WebkitMaskSize: size, maskRepeat: 'repeat', WebkitMaskRepeat: 'repeat' }
})
// Immich's estimate for a month not loaded yet: its items at an average 3:2 in rows of the target height.
function estimate(count: number) {
  const rows = Math.max(1, Math.ceil((1.5 * count * rowHeight.value * 0.7) / Math.max(1, width.value)))
  return MONTH_HEADER.value + HEADER.value + rows * (rowHeight.value + SPACING_REF.value) + DAY_GAP.value
}

const layout = computed(() => {
  const out: Month[] = []
  let top = 0
  if (!width.value) return { months: out, total: 0 }
  for (const b of props.buckets) {
    const items = props.months[b.month]
    const laid = items ? layoutMonth(b.month, items) : null
    const height = laid ? laid.height : estimate(b.count)
    out.push({ month: b.month, count: items?.length ?? b.count, top, height, days: laid?.days ?? null })
    top += height
  }
  return { months: out, total: top }
})
const byMonth = computed(() => new Map(layout.value.months.map((m) => [m.month, m])))
function monthAt(y: number) {
  const list = layout.value.months
  let lo = 0
  let hi = list.length - 1
  while (lo < hi) {
    const mid = (lo + hi + 1) >> 1
    if (list[mid]!.top <= y) lo = mid
    else hi = mid - 1
  }
  return list[lo]
}

// --- what is drawn -----------------------------------------------------------------------------------
const positionNow = () => Math.max(0, scrollYRaw - start.value)
const position = computed(() => Math.max(0, scrollY.value - start.value)) // scrubber
// The drawn window moves in steps of 200 px (well inside the 600 px margin), so scrolling does not
// re-render the gallery on every frame.
const STEP = 200
const windowTop = ref(0)
const dragging = ref(false) // the scrubber is being dragged
function setScroll(y: number) {
  scrollYRaw = y
  scrollY.value = y
  const w = Math.floor(positionNow() / STEP) * STEP
  if (w !== windowTop.value) windowTop.value = w
}
watch(offset, () => setScroll(scrollYRaw))
const visible = computed(() => {
  const lo = windowTop.value - EXPAND
  const hi = windowTop.value + STEP + viewport.value + EXPAND
  const headers: { key: string; label: string; meta: string; x: number; y: number; w: number; ids: string[] }[] = []
  const monthHeads: { key: string; label: string; y: number }[] = []
  const tiles: { asset: LensAsset; x: number; y: number; w: number; h: number; soon: boolean }[] = []
  // Items on screen are fetched first; those in the margin (rendered ahead of scrolling) after them.
  const onLo = windowTop.value
  const onHi = windowTop.value + STEP + viewport.value
  const placeholders: { key: string; y: number; h: number }[] = []
  for (const m of layout.value.months) {
    if (m.top > hi) break
    if (m.top + m.height < lo) continue
    monthHeads.push({ key: m.month, label: monthLabel(m.month), y: m.top })
    if (!m.days) {
      placeholders.push({ key: m.month, y: m.top, h: m.height })
      continue
    }
    for (const d of m.days) {
      const dayTop = m.top + d.top
      if (dayTop > hi || dayTop + HEADER.value + d.layout.height < lo) continue
      headers.push({ key: `${m.month}:${d.key}`, label: d.label, meta: d.meta, x: d.start, y: dayTop, w: d.layout.width, ids: d.ids })
      const base = dayTop + HEADER.value
      const first = firstBelow(d.layout.boxes, lo - base)
      const last = firstStartingBelow(d.layout.boxes, hi - base)
      for (let i = first; i < last; i++) {
        const b = d.layout.boxes
        const y = base + b[i * 4]!
        const h = b[i * 4 + 3]!
        tiles.push({ asset: d.items[i]!, x: d.start + b[i * 4 + 1]!, y, w: b[i * 4 + 2]!, h, soon: y + h > onLo && y < onHi })
      }
    }
  }
  return { headers, tiles, placeholders, monthHeads }
})

// Months near the viewport (one more screen each way) are requested before they come into view; while
// the scrubber is dragged, only where it stops.
watch(
  () => {
    if (dragging.value) return ''
    const lo = windowTop.value - viewport.value - EXPAND
    const hi = windowTop.value + STEP + 2 * viewport.value + EXPAND
    return layout.value.months.filter((m) => !m.days && m.top <= hi && m.top + m.height >= lo).map((m) => m.month).join()
  },
  (list) => list && list.split(',').forEach((m) => emit('need', m)),
  { immediate: true },
)

// --- scrolling and anchoring ---------------------------------------------------------------------------
// The month at the top of the viewport and how far into it (a fraction): kept when heights change.
let anchor: { month: string; fraction: number } | null = null
let holdAnchorUntil = 0
const scrolling = ref(false)
let scrollTimer: ReturnType<typeof setTimeout> | undefined
function remember() {
  const y = positionNow()
  if (scrollYRaw < start.value || !layout.value.months.length) return void (anchor = null)
  const m = monthAt(y)
  if (m) anchor = { month: m.month, fraction: m.height ? (y - m.top) / m.height : 0 }
}
let frame = 0
function onScroll() {
  if (frame) return
  frame = requestAnimationFrame(() => {
    frame = 0
    setScroll(window.scrollY)
    if (Date.now() > holdAnchorUntil) remember()
    if (!scrolling.value) scrolling.value = true
    clearTimeout(scrollTimer)
    scrollTimer = setTimeout(() => (scrolling.value = false), 1200)
  })
}
watch(
  () => layout.value,
  () => {
    if (!anchor) return
    const m = byMonth.value.get(anchor.month)
    if (!m) return
    const target = start.value + m.top + anchor.fraction * m.height
    if (Math.abs(window.scrollY - target) > 1) {
      window.scrollTo({ top: target, behavior: 'instant' })
      setScroll(window.scrollY)
    }
  },
  { flush: 'post' },
)
function goTo(month: string, fraction = 0) {
  const m = byMonth.value.get(month)
  if (!m) return
  anchor = { month, fraction }
  holdAnchorUntil = Date.now() + 900 // until the month has loaded and been laid out
  if (!dragging.value) emit('need', month)
  window.scrollTo({ top: start.value + m.top + fraction * m.height, behavior: 'instant' })
  setScroll(window.scrollY)
}
function seek(y: number) {
  const m = monthAt(y)
  if (m) goTo(m.month, m.height ? (y - m.top) / m.height : 0)
}
function onDrag(active: boolean) {
  dragging.value = active
  if (active) holdAnchorUntil = Date.now() + 60_000
  else {
    holdAnchorUntil = Date.now() + 900
  }
}

let observer: ResizeObserver | null = null
let resizeFrame = 0
let media: MediaQueryList | null = null
const onMedia = () => (coarse.value = !!media?.matches)
onMounted(() => {
  // Phone-sized touch screens get the drag handle (mobile design); tablets and desktops the month column.
  media = window.matchMedia('(pointer: coarse) and (max-width: 767px)')
  onMedia()
  media.addEventListener('change', onMedia)
  measure()
  setScroll(window.scrollY)
  // The gallery sets its own height, so its observer fires again after every layout: measuring in the next
  // frame (not inside the callback) avoids a resize loop (reported by WebKit) and keeps the anchor correction.
  observer = new ResizeObserver(() => {
    cancelAnimationFrame(resizeFrame)
    resizeFrame = requestAnimationFrame(() => {
      remember()
      measure()
    })
  })
  if (root.value) observer.observe(root.value)
  window.addEventListener('scroll', onScroll, { passive: true })
  window.addEventListener('resize', measure)
})
onBeforeUnmount(() => {
  observer?.disconnect()
  cancelAnimationFrame(resizeFrame)
  media?.removeEventListener('change', onMedia)
  window.removeEventListener('scroll', onScroll)
  window.removeEventListener('resize', measure)
  cancelAnimationFrame(frame)
  clearTimeout(scrollTimer)
})

// --- selection and labels ----------------------------------------------------------------------------
const selecting = computed(() => props.selected.size > 0)
const daySelected = (ids: string[]) => ids.length > 0 && ids.every((x) => props.selected.has(x))
// Accessible names: one formatter per language, each name made once per item.
const formatter = computed(() => new Intl.DateTimeFormat(locale.value, { dateStyle: 'medium', timeStyle: 'short' }))
const labels = new Map<string, string>()
watch([locale, field], () => labels.clear())
function label(asset: LensAsset) {
  let l = labels.get(asset.id)
  if (!l) {
    l = `${asset.kind === 'video' ? t('lens.video') : t('lens.photo')}, ${formatter.value.format(toDate(asset[field.value] ?? asset.taken_at))}`
    labels.set(asset.id, l)
  }
  return l
}
const scrubberMonths = computed<ScrubberMonth[]>(() => layout.value.months.map((m) => ({ month: m.month, top: m.top, height: m.height, count: m.count })))
// Scroll state for the scrubber in a stable holder: the gallery template does not read it, so scrolling
// re-renders the scrubber only.
const live = { position, scrolling: computed(() => scrolling.value || dragging.value) }
// Not while a media viewer is open (the scrubber belongs to the gallery, D-130).
const viewers = useLensViewers()
const showScrubber = computed(() => layout.value.months.length > 1 && layout.value.total > viewport.value * 1.2)
// While the scrubber is shown it is the only scroll indicator (as in Immich): the page keeps scrolling natively
// (wheel, trackpad momentum, touch, keyboard, Safari's collapsing toolbars), only its scrollbar is not drawn.
// Without a scrubber (a short gallery) the browser's scrollbar stays.
useScrubbedPage(showScrubber)
defineExpose({ goTo })
</script>

<template>
  <!-- The month column is fixed to the window (LensScrubber); while it shows, the page keeps its end free for
       it (`html.lens-scrubbed`, main.css), so photos end where the column begins. -->
  <div class="relative">
    <div :id="id" ref="root" data-gallery class="relative min-w-0 flex-1" :style="{ height: `${layout.total}px` }">
      <!-- A month whose items are on their way: its title, then rows of tiles at the gallery's row height and
           spacing (one masked element, however tall), and the Lens logo if it takes longer than 0.4 s. -->
      <div v-for="p in visible.placeholders" :key="`p:${p.key}`" class="pointer-events-none absolute inset-x-0" :style="{ top: `${p.y}px`, height: `${p.h}px` }">
        <div :style="{ marginTop: `${MONTH_HEADER}px` }" class="h-4 w-32 rounded bg-(--ui-bg-elevated)" aria-hidden="true" />
        <div class="mt-5 animate-pulse bg-(--ui-bg-elevated) rtl:[mask-position:right_top] rtl:[-webkit-mask-position:right_top]" :style="[skeleton, { height: `calc(100% - ${MONTH_HEADER + 56}px)` }]" aria-hidden="true" />
        <div class="absolute inset-x-0 bottom-0" :style="{ top: `${MONTH_HEADER}px` }">
          <div class="sticky top-[calc(50vh-22px)] flex justify-center"><LensLoadingMark /></div>
        </div>
      </div>
      <h2
        v-for="mh in visible.monthHeads"
        :key="`m:${mh.key}`"
        class="absolute inset-x-0 flex items-start truncate font-title text-xl font-semibold tracking-[-0.025em] text-(--ui-text-highlighted) sm:text-[26px]"
        :style="{ top: `${mh.y}px`, height: `${MONTH_HEADER}px` }"
      >
        {{ mh.label }}
      </h2>
      <!-- A day's title starts at its first photo, like the month title above (design 10); the day's selection
           circle follows it, so hovering or selecting never moves the title. -->
      <div
        v-for="h in visible.headers"
        :key="`h:${h.key}`"
        class="group/day absolute flex items-end gap-2 overflow-clip pb-2"
        :style="{ insetInlineStart: `${h.x}px`, top: `${h.y}px`, width: `${Math.max(h.w, 140)}px`, height: `${HEADER}px` }"
      >
        <h3 class="flex min-w-0 items-baseline gap-2 truncate">
          <span class="text-[15px] font-semibold text-(--ui-text-highlighted) sm:text-[17px]">{{ h.label }}</span>
          <span class="truncate text-[13px] text-(--ui-text-dimmed) sm:text-sm">{{ h.meta }}</span>
        </h3>
        <button
          type="button"
          class="grid shrink-0 place-items-center overflow-clip rounded-full text-(--ui-text-muted) outline-none transition-[opacity,width] duration-150 hover:text-(--ui-text-highlighted) focus-visible:w-5 focus-visible:opacity-100 focus-visible:ring-2 focus-visible:ring-(--ui-primary)"
          :class="selecting || daySelected(h.ids) ? 'w-5 opacity-100' : 'w-0 opacity-0 group-hover/day:w-5 group-hover/day:opacity-100'"
          :aria-label="$t('lens.selectDay', { day: h.label })"
          :aria-pressed="daySelected(h.ids)"
          @click="emit('toggleMany', h.ids)"
        >
          <UIcon :name="daySelected(h.ids) ? 'i-lucide-circle-check' : 'i-lucide-circle'" class="size-5" :class="daySelected(h.ids) ? 'text-(--ui-primary)' : ''" />
        </button>
      </div>
      <!-- Day headers above, items in their own list (a list may only contain list items). -->
      <div role="list" :aria-label="$t('lens.nav.photos')" class="pointer-events-none absolute inset-0">
        <div
          v-for="tile in visible.tiles"
          :key="tile.asset.id"
          role="listitem"
          class="pointer-events-auto absolute"
          :style="{ insetInlineStart: `${tile.x}px`, top: `${tile.y}px`, width: `${tile.w}px`, height: `${tile.h}px` }"
        >
          <LensTile
            :asset="tile.asset"
            :width="tile.w"
            :height="tile.h"
            :selected="selected.has(tile.asset.id)"
            :selecting="selecting"
            :label="label(tile.asset)"
            :priority="tile.soon ? 'high' : 'low'"
            :preview="range?.state(tile.asset.id)"
            :endpoint="range?.endpoint(tile.asset.id)"
            @open="emit('open', tile.asset)"
            @toggle="(range: boolean) => emit('toggle', tile.asset, range)"
          />
        </div>
      </div>
    </div>
    <LensScrubber
      v-if="showScrubber && !viewers"
      :months="scrubberMonths"
      :total="layout.total"
      :live="live"
      :touch="coarse"
      :controls="id"
      @seek="seek"
      @seek-month="(m: string) => goTo(m)"
      @drag="onDrag"
    />
  </div>
</template>
