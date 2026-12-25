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
//
// Touch screens: the page is never moved by script while a finger or its momentum may be moving it. Safari on
// iOS prepares the page ahead of a gesture from its speed; a script jump during one reads as an enormous speed,
// and it then draws the whole page between the two places: 9 GB for 20,000 items, and the page is killed
// (docs/native/INCIDENT-2026-12-23.md). Until the page rests, the drawn content is shifted instead (`drift`);
// the page then moves once, by the same amount, and nothing on screen changes.
// Not covered: iOS's own return to the top (a tap on the status bar), which crosses the whole page by itself.
const props = defineProps<{
  buckets: LensBucket[]
  months: Record<string, LensAsset[] | undefined>
  selected: Set<string>
  dateField?: 'taken_at' | 'trashed_at'
  range?: RangePreview | null
}>()
const emit = defineEmits<{
  // A month to load. `near`: only while it is close to the window (it may be dropped from the queue).
  need: [month: string, near?: boolean]
  near: [months: string[]] // the months close to the window now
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
  if (!drift.value) tail.value = Math.max(0, document.documentElement.scrollHeight - offset.value - layout.value.total)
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
  short: boolean // little room: the date alone, without weekday, year (the month title has it) or note
  meta: string // "9 items · Algarve" (design 10)
  items: LensAsset[]
  ids: string[]
  layout: Justified
  top: number // within the month
  start: number // inline start within the row
  room: number // width its title may take, up to the next day beside it
  wide: number // width its title takes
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

// The date alone, for a day too narrow for its whole title.
const shortFormat = computed(() => new Intl.DateTimeFormat(locale.value, { day: 'numeric', month: 'short' }))
function shortLabel(key: string) {
  const [y, m, d] = key.split('-').map(Number)
  return shortFormat.value.format(new Date(y!, m! - 1, d!))
}
// Width of a day title's date in its own font (see the template's h3).
let pen: CanvasRenderingContext2D | null = null
const widths = new Map<string, number>()
// Web fonts arrive after the first layout (the Arabic one above all): measured again then.
const fontsSeen = ref(0)
function fontsLoaded() {
  widths.clear()
  fontsSeen.value++
}
function textWidth(text: string) {
  const font = `600 ${phone.value ? 15 : 17}px ${getComputedStyle(root.value!).fontFamily}`
  const key = `${font}|${text}`
  let w = widths.get(key)
  if (w === undefined) {
    pen ??= document.createElement('canvas').getContext('2d')
    if (pen) pen.font = font
    w = Math.ceil(pen?.measureText(text).width ?? text.length * 9)
    widths.set(key, w)
  }
  return w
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
const cache = new Map<string, { items: LensAsset[]; width: number; row: number; field: string; lang: string; fonts: number; days: Day[]; height: number }>()
function layoutMonth(month: string, items: LensAsset[]) {
  const hit = cache.get(month)
  if (hit && hit.items === items && hit.width === width.value && hit.row === rowHeight.value && hit.field === field.value && hit.lang === locale.value && hit.fonts === fontsSeen.value) return hit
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
    // A day of one upright photo is narrower than its date: the next day starts after both.
    const label = dayLabel(g.key)
    const slot = Math.min(width.value, Math.max(layout.width, textWidth(shortLabel(g.key)) + 2))
    const need = slot + (x > 0 ? DAY_GAP.value : 0)
    if (x > 0 && x + need > width.value) {
      y += rowTall
      x = 0
      rowTall = 0
    }
    const start = x > 0 ? x + DAY_GAP.value : 0
    const before = days.at(-1)
    if (x > 0 && before) before.room = start - DAY_GAP.value - before.start
    days.push({ key: g.key, label, short: false, meta: dayMeta(g.items), items: g.items, ids: g.items.map((a) => a.id), layout, top: y, start, room: width.value - start, wide: 0 })
    x = start + slot
    rowTall = Math.max(rowTall, HEADER.value + layout.height + spacing)
  }
  for (const d of days) {
    const full = textWidth(d.label) + 2
    d.short = full > d.room
    d.wide = Math.min(d.room, Math.max(d.layout.width, 140, d.short ? 0 : full))
  }
  const result = { items, width: width.value, row: rowHeight.value, field: field.value, lang: locale.value, fonts: fontsSeen.value, days, height: y + rowTall + DAY_GAP.value }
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
// `drift`: how far the drawn content is shifted from its own place in the page (0 at rest, see the top).
const drift = ref(0)
const tail = ref(0) // page below the gallery
const rawPosition = () => scrollYRaw - start.value - drift.value
const positionNow = () => Math.max(0, rawPosition())
const position = computed(() => Math.max(0, scrollY.value - start.value - drift.value)) // scrubber
const lastPosition = computed(() => Math.max(0, layout.value.total + tail.value + under.value - viewport.value))
// The drawn window moves in steps of 200 px (well inside the 600 px margin), so scrolling does not
// re-render the gallery on every frame.
const STEP = 200
const windowTop = ref(0)
const dragging = ref(false) // the scrubber is being dragged
function setScroll(y: number) {
  scrollYRaw = y
  scrollY.value = y
  redraw()
}
function redraw() {
  const w = Math.floor(positionNow() / STEP) * STEP
  if (w !== windowTop.value) windowTop.value = w
}
watch(offset, () => setScroll(scrollYRaw))
const visible = computed(() => {
  const margin = afloat.value ? 0 : EXPAND // shifted content must not lengthen the page
  const lo = windowTop.value - margin
  const hi = windowTop.value + STEP + viewport.value + margin
  const headers: { key: string; label: string; short: string; meta: string; x: number; y: number; w: number; ids: string[] }[] = []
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
      headers.push({ key: `${m.month}:${d.key}`, label: d.label, short: d.short ? shortLabel(d.key) : '', meta: d.meta, x: d.start, y: dayTop, w: d.wide, ids: d.ids })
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

// --- very fast scrolling -----------------------------------------------------------------------------
// Pictures passed in a fraction of a second are neither requested nor decoded: new tiles keep their plain
// background until the gallery slows down, then those on screen load first and the margin right after. Tiles
// that already have a picture keep it, and ordinary scrolling never gets here.
const FAST = 5 // screens a second
const CALM = 2.5
const hurried = ref(false)
const easing = ref(false) // just slowed down: the tiles on screen first
let paceAt: { y: number; t: number } | null = null
let calmTimer: ReturnType<typeof setTimeout> | undefined
let easeTimer: ReturnType<typeof setTimeout> | undefined
function pace(y: number) {
  const t = performance.now()
  const last = paceAt
  paceAt = { y, t }
  if (!last || t - last.t > 200) return
  const screens = (Math.abs(y - last.y) / Math.max(1, t - last.t)) * (1000 / Math.max(1, viewport.value))
  if (screens > (hurried.value ? CALM : FAST)) hurry()
  else if (hurried.value) calm()
}
function hurry() {
  hurried.value = true
  clearTimeout(calmTimer)
  calmTimer = setTimeout(calm, 120)
}
function calm() {
  clearTimeout(calmTimer)
  if (!hurried.value) return
  easing.value = true
  hurried.value = false
  clearTimeout(easeTimer)
  easeTimer = setTimeout(() => (easing.value = false), 200)
}

// Months near the viewport (one more screen each way) are requested before they come into view; while
// the scrubber is dragged, only where it pauses or stops.
watch(
  () => {
    if (dragging.value && hurried.value) return ''
    const lo = windowTop.value - viewport.value - EXPAND
    const hi = windowTop.value + STEP + 2 * viewport.value + EXPAND
    return layout.value.months.filter((m) => !m.days && m.top <= hi && m.top + m.height >= lo).map((m) => m.month).join()
  },
  (list) => {
    const near = list ? list.split(',') : []
    emit('near', near)
    near.forEach((m) => emit('need', m, true))
  },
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
  if (rawPosition() < 0 || !layout.value.months.length) return void (anchor = null)
  const m = monthAt(y)
  if (m) anchor = { month: m.month, fraction: m.height ? (y - m.top) / m.height : 0 }
}
let frame = 0
function onScroll() {
  if (frame) return
  frame = requestAnimationFrame(() => {
    frame = 0
    lastScroll = performance.now()
    pace(window.scrollY)
    setScroll(window.scrollY)
    if (drift.value) {
      // Back at the page's own header: nothing above to shift, so the page takes over at once.
      if (!afloat.value && scrollYRaw < start.value + viewport.value) land()
      else settle()
    }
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
    if (moving()) return place()
    const target = start.value + m.top + anchor.fraction * m.height
    if (Math.abs(window.scrollY - target) > 1) {
      moveTo(target)
    }
  },
  { flush: 'post' },
)
function goTo(month: string, fraction = 0) {
  const m = byMonth.value.get(month)
  if (!m) return
  anchor = { month, fraction }
  holdAnchorUntil = Date.now() + 900 // until the month has loaded and been laid out
  if (dragging.value) hurry()
  else emit('need', month)
  if (touch.value && dragging.value) return place()
  moveTo(start.value + m.top + fraction * m.height)
}
function seek(y: number) {
  const m = monthAt(y)
  if (m) goTo(m.month, m.height ? (y - m.top) / m.height : 0)
}
function onDrag(active: boolean) {
  if (active) measure()
  dragging.value = active
  if (touch.value) {
    afloat.value = true
    if (!active) settle()
  }
  holdAnchorUntil = Date.now() + (active ? 60_000 : 900)
}

// --- touch: shifting the content until the page rests ------------------------------------------------
const REST = 100 // ms without a scroll event, no finger down: the gesture and its momentum are over
const touch = ref(false) // a touch screen
const afloat = ref(false) // the handle chose a place the page has not moved to yet
let fingers = 0
let lastScroll = 0
let settleTimer: ReturnType<typeof setTimeout> | undefined
const moving = () => touch.value && (dragging.value || afloat.value || fingers > 0 || performance.now() - lastScroll < REST)
function moveTo(top: number) {
  window.scrollTo({ top, behavior: 'instant' })
  paceAt = null // a jump is not a speed
  drift.value = 0
  setScroll(window.scrollY)
}
// Shows the anchor at the top of the window without moving the page.
function place() {
  const m = anchor && byMonth.value.get(anchor.month)
  if (!m) return
  const y = Math.min(lastPosition.value, m.top + anchor!.fraction * m.height)
  drift.value = scrollYRaw - start.value - y
  redraw()
  if (!dragging.value) settle()
}
function settle() {
  clearTimeout(settleTimer)
  settleTimer = setTimeout(() => {
    if (dragging.value || (!drift.value && !afloat.value)) return
    if (fingers > 0 || performance.now() - lastScroll < REST) return settle()
    land()
  }, REST)
}
function land() {
  clearTimeout(settleTimer)
  const top = start.value + rawPosition()
  afloat.value = false
  holdAnchorUntil = Math.max(holdAnchorUntil, Date.now() + 900)
  moveTo(top)
}
function onTouch(e: TouchEvent) {
  fingers = e.touches.length
  // The page is scrolled by hand before it moved: the content follows the finger from where it is shown.
  if (e.type === 'touchstart' && !dragging.value) holdAnchorUntil = 0
  if (!fingers && drift.value) settle()
}

const TOUCHES = ['touchstart', 'touchend', 'touchcancel'] as const
let observer: ResizeObserver | null = null
let resizeFrame = 0
let media: MediaQueryList | null = null
let touchMedia: MediaQueryList | null = null
const onMedia = () => {
  coarse.value = !!media?.matches
  touch.value = !!touchMedia?.matches
}
onMounted(() => {
  document.fonts?.addEventListener('loadingdone', fontsLoaded)
  // Phone-sized touch screens get the drag handle (mobile design); tablets and desktops the month column.
  media = window.matchMedia('(pointer: coarse) and (max-width: 767px)')
  touchMedia = window.matchMedia('(pointer: coarse)')
  onMedia()
  touchMedia.addEventListener('change', onMedia)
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
  for (const type of TOUCHES) window.addEventListener(type, onTouch, { passive: true, capture: true })
})
onBeforeUnmount(() => {
  document.fonts?.removeEventListener('loadingdone', fontsLoaded)
  observer?.disconnect()
  cancelAnimationFrame(resizeFrame)
  media?.removeEventListener('change', onMedia)
  touchMedia?.removeEventListener('change', onMedia)
  for (const type of TOUCHES) window.removeEventListener(type, onTouch, { capture: true })
  for (const timer of [settleTimer, calmTimer, easeTimer]) clearTimeout(timer)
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
const live = {
  position,
  scrolling: computed(() => scrolling.value || dragging.value),
  atEnd: computed(() => position.value > 0 && position.value >= lastPosition.value - 2),
}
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
      <!-- What is drawn. A box without height of its own: a layer as tall as the library would cost its full
           size in memory. It is shifted (`drift`) only while a gesture may still be moving the page. -->
      <div class="absolute inset-x-0 h-0" :style="{ top: `${drift}px` }">
      <!-- While the page has not moved yet, the page's own header must not show behind the chosen place. -->
      <div v-if="afloat" class="absolute inset-x-0 bg-(--cloudy-canvas)" :style="{ top: `${position}px`, height: `${viewport}px` }" aria-hidden="true" />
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
        :style="{ insetInlineStart: `${h.x}px`, top: `${h.y}px`, width: `${h.w}px`, height: `${HEADER}px` }"
      >
        <h3 class="flex min-w-0 items-baseline gap-2 truncate">
          <span class="text-[15px] font-semibold text-(--ui-text-highlighted) sm:text-[17px]" :aria-hidden="h.short ? true : undefined">{{ h.short || h.label }}</span>
          <span v-if="h.short" class="sr-only">{{ h.label }}, {{ h.meta }}</span>
          <span v-else class="truncate text-[13px] text-(--ui-text-dimmed) sm:text-sm">{{ h.meta }}</span>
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
      <div role="list" :aria-label="$t('lens.nav.photos')" class="pointer-events-none absolute inset-x-0 top-0 h-0">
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
            :hold="hurried || (easing && !tile.soon)"
            :preview="range?.state(tile.asset.id)"
            :endpoint="range?.endpoint(tile.asset.id)"
            @open="emit('open', tile.asset)"
            @toggle="(range: boolean) => emit('toggle', tile.asset, range)"
          />
        </div>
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
