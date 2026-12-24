<script setup lang="ts">
import type { LensAsset } from '~/utils/types'
import { cachedPlaceholder, requestPlaceholder } from '~/utils/placeholder'

// A Lens thumbnail: the still image, video and Live Photo badges, and the hover preview.
// The video element exists only while a preview plays; it fades in once frames are decoding (no black
// frame) and is removed on leave, which also aborts its download. Touch: holding a Live Photo plays its
// motion (like the Photos app); videos open on tap as before.
// `width` (CSS pixels) switches to gallery mode: the tile in the picture's own proportions, or the 1920 px
// preview when the box is large for the screen (srcset), never a crop of a square thumbnail when a tile exists.
// Loading is progressive: the item's ThumbHash (a blurred 32 px picture decoded on the device, right after
// the tile is laid out) is painted first, then each tile fades in on its own as it arrives; a tile already
// decoded (scrolled back to) shows without a fade. Galleries only render items near the viewport, so tiles load eagerly, those on screen first
// (`priority`); a tile scrolled away before it arrived cancels its download.
const props = withDefaults(
  defineProps<{
    asset: Pick<LensAsset, 'id' | 'kind' | 'thumb' | 'motion' | 'live' | 'duration' | 'processing'> &
      Partial<Pick<LensAsset, 'tile' | 'preview' | 'width' | 'height' | 'stack' | 'thumbhash'>>
    badges?: boolean
    rounded?: string
    width?: number
    priority?: 'high' | 'low' | 'auto'
    hold?: boolean // passed at speed: neither request nor decode anything yet
  }>(),
  { badges: true, rounded: 'rounded-sm', width: 0, priority: 'auto', hold: false },
)
const wanted = ref(!props.hold) // once wanted, a picture is never taken away again
watch(() => props.hold, (hold) => !hold && (wanted.value = true))
const placeholder = ref<string | null>(null)
let cancelPlaceholder: (() => void) | undefined
watch(
  [() => props.asset.thumbhash, wanted],
  ([hash]) => {
    cancelPlaceholder?.()
    placeholder.value = cachedPlaceholder(hash)
    if (hash && !placeholder.value && wanted.value) cancelPlaceholder = requestPlaceholder(hash, props.priority === 'high', (url) => (placeholder.value = url))
  },
  { immediate: true },
)
onBeforeUnmount(() => cancelPlaceholder?.())
function onLoad() {
  loaded.value = true
  cancelPlaceholder?.() // arrived first: no placeholder needed
}
const img = ref<HTMLImageElement>()
const loaded = ref(false)
const instant = ref(false) // already decoded when shown: no fade
const broken = ref(false)
watch(img, (el) => {
  if (el?.complete && el.naturalWidth) {
    loaded.value = true
    instant.value = true
    cancelPlaceholder?.()
  }
}, { flush: 'post' })
watch(() => props.asset.tile || props.asset.thumb, () => {
  loaded.value = false
  instant.value = false
  broken.value = false
})
onBeforeUnmount(() => {
  // Leaving before the picture arrived: stop its download, so fast scrolling or a jump does not queue
  // pictures nobody will see ahead of the ones on screen.
  const el = img.value
  if (el && !el.complete) {
    el.removeAttribute('srcset')
    el.removeAttribute('src')
  }
})
const TILE_STRETCH = 1.25
const ratio = computed(() => (props.asset.width && props.asset.height ? props.asset.width / props.asset.height : 1))
const fitWidth = (boxW: number, boxH: number) => Math.round(Math.min(boxW, boxH * ratio.value))
const src = computed(() => (props.width && props.asset.tile) || props.asset.thumb)
// `sizes` comes before `srcset` and `src` in the template: WebKit picks a candidate as soon as they are set,
// and without `sizes` it would take the preview for a full-width image.
const srcset = computed(() => {
  const a = props.asset
  if (!props.width || !a.tile) return undefined
  // The 480 px tile is declared 1.25 times its width: a gallery tile may be enlarged that much (rows up to
  // 300 px on a 2x screen, every default row) before the 1920 px preview, 5 to 10 times heavier, is chosen.
  const parts = [`${a.tile} ${Math.round(fitWidth(1440, 480) * TILE_STRETCH)}w`]
  if (a.preview) parts.push(`${a.preview} ${fitWidth(1920, 1920)}w`)
  return parts.join(', ')
})
const hover = useHoverPreferences()
const { t } = useI18n()

const playing = ref(false) // the video element is present
const shown = ref(false) // frames are on screen
const progress = ref(0)
const current = ref(0)
const video = ref<HTMLVideoElement>()
let timer: ReturnType<typeof setTimeout> | undefined
let token = 0

const kind = computed(() => (props.asset.kind === 'video' ? 'video' : props.asset.live ? 'live' : null))
const canPreview = computed(() => !!props.asset.motion && !!kind.value && hover.allowed(kind.value))

function start(delay = hover.HOVER_DELAY) {
  if (!canPreview.value || playing.value) return
  clearTimeout(timer)
  const mine = ++token
  timer = setTimeout(() => {
    if (mine !== token) return
    claimPreview(props.asset.id, stop)
    playing.value = true
  }, delay)
}
function stop() {
  token++
  clearTimeout(timer)
  const v = video.value
  if (v) {
    v.pause()
    v.removeAttribute('src') // aborts a download in progress and frees the decoder
    v.load()
  }
  playing.value = false
  shown.value = false
  progress.value = 0
  current.value = 0
  releasePreview(props.asset.id)
}
function onPlaying() {
  shown.value = true
}
function onTime() {
  const v = video.value
  if (!v?.duration) return
  progress.value = Math.min(1, v.currentTime / v.duration)
  current.value = v.currentTime
}
function onEnded() {
  // Live Photos play once and return to the still; videos loop while the pointer stays.
  if (kind.value === 'live') stop()
}
watch(video, (v) => {
  if (!v) return
  v.muted = true // before play(): Safari and Chrome only autoplay muted media
  v.play().catch(() => stop())
})

function onEnter(e: PointerEvent) {
  if (e.pointerType === 'mouse') start()
}
function onLeave(e: PointerEvent) {
  if (e.pointerType === 'mouse' || playing.value) stop()
}
// Touch: press and hold a Live Photo; the tap that ends a hold does not also open the viewer.
let suppressClick = false
function onTouchStart(e: PointerEvent) {
  if (e.pointerType === 'mouse' || kind.value !== 'live') return
  start(300)
}
function onTouchEnd(e: PointerEvent) {
  if (e.pointerType === 'mouse') return
  if (playing.value) suppressClick = true
  stop()
}
function onClickCapture(e: MouseEvent) {
  if (!suppressClick) return
  suppressClick = false
  e.preventDefault()
  e.stopPropagation()
}
onBeforeUnmount(stop)
// Leaving the viewport (virtualised grids unmount tiles; other grids scroll them away) stops playback.
const root = ref<HTMLElement>()
let io: IntersectionObserver | null = null
watch(playing, (on) => {
  io?.disconnect()
  io = null
  if (on && root.value && 'IntersectionObserver' in window) {
    io = new IntersectionObserver(([entry]) => entry && !entry.isIntersecting && stop())
    io.observe(root.value)
  }
})
onBeforeUnmount(() => io?.disconnect())

const time = (s: number) => `${Math.floor(s / 60)}:${String(Math.floor(s % 60)).padStart(2, '0')}`
// While a video previews, its badge counts down from the full length.
const remaining = computed(() => {
  const d = props.asset.duration || 0
  return shown.value ? Math.max(0, d - current.value) : d
})
</script>

<template>
  <span
    ref="root"
    class="relative block size-full overflow-clip bg-(--ui-bg-elevated) bg-cover bg-center"
    :class="rounded"
    :style="placeholder && !instant ? { backgroundImage: `url(${placeholder})` } : undefined"
    @pointerenter="onEnter"
    @pointerleave="onLeave"
    @pointerdown="onTouchStart"
    @pointerup="onTouchEnd"
    @pointercancel="onTouchEnd"
    @click.capture="onClickCapture"
    @contextmenu="kind === 'live' && playing ? $event.preventDefault() : undefined"
  >
    <img
      v-if="src && !broken && wanted"
      ref="img"
      :sizes="srcset ? `${Math.ceil(width)}px` : undefined"
      :srcset="srcset"
      :src="src"
      alt=""
      :loading="width ? 'eager' : 'lazy'"
      :fetchpriority="priority"
      decoding="async"
      draggable="false"
      class="size-full object-cover"
      :class="[loaded ? 'opacity-100' : 'opacity-0', instant ? '' : 'transition-opacity duration-200 ease-out motion-reduce:transition-none']"
      @load="onLoad"
      @error="broken = true"
    >
    <span v-else-if="wanted || !src" class="grid size-full place-items-center text-(--ui-text-dimmed)" :class="placeholder ? 'bg-black/25 text-white/80' : ''">
      <UIcon v-if="broken || asset.processing === 'failed'" name="i-lucide-image-off" class="size-6" />
      <UIcon v-else name="i-lucide-loader-circle" class="size-5 animate-spin" />
    </span>
    <video
      v-if="playing && asset.motion"
      ref="video"
      :src="asset.motion"
      muted
      playsinline
      disablepictureinpicture
      disableremoteplayback
      preload="auto"
      :loop="kind === 'video'"
      aria-hidden="true"
      tabindex="-1"
      class="pointer-events-none absolute inset-0 size-full object-cover transition-opacity duration-200"
      :class="shown ? 'opacity-100' : 'opacity-0'"
      @playing="onPlaying"
      @timeupdate="onTime"
      @ended="onEnded"
      @error="stop"
    />
    <template v-if="badges">
      <span
        v-if="asset.kind === 'video'"
        class="absolute end-1.5 top-1.5 flex items-center gap-1 rounded bg-black/55 px-1.5 py-0.5 text-[11px] font-medium tabular-nums text-white backdrop-blur-[2px]"
      >
        <UIcon :name="shown ? 'i-lucide-volume-x' : 'i-lucide-play'" class="size-3" :class="shown ? '' : 'fill-white'" />{{ asset.duration ? time(remaining) : '' }}
      </span>
      <span
        v-else-if="asset.live"
        class="absolute end-1.5 top-1.5 flex items-center gap-1 rounded-full px-1.5 py-0.5 text-[10px] font-semibold uppercase tracking-wide text-white transition-colors"
        :class="shown ? 'bg-black/55' : 'bg-transparent'"
        :title="$t('lens.viewer.live')"
      >
        <svg viewBox="0 0 24 24" class="size-4 drop-shadow" :class="shown ? 'animate-[spin_3s_linear_infinite]' : ''" aria-hidden="true">
          <circle cx="12" cy="12" r="3" fill="currentColor" />
          <circle cx="12" cy="12" r="6.5" fill="none" stroke="currentColor" stroke-width="1.6" />
          <circle cx="12" cy="12" r="10" fill="none" stroke="currentColor" stroke-width="1.4" stroke-dasharray="1.6 2.4" />
        </svg>
        <span v-if="shown">{{ t('lens.viewer.liveShort') }}</span>
        <span class="sr-only">{{ $t('lens.viewer.live') }}</span>
      </span>
      <span
        v-if="asset.stack && asset.stack.cover === asset.id && asset.stack.count > 1"
        class="absolute end-1.5 bottom-1.5 flex items-center gap-1 rounded bg-black/55 px-1.5 py-0.5 text-[11px] font-medium tabular-nums text-white backdrop-blur-[2px]"
        :title="$t('lens.stack.count', { count: asset.stack.count })"
      >
        <UIcon name="i-lucide-layers" class="size-3" />{{ asset.stack.count }}
        <span class="sr-only">{{ $t('lens.stack.count', { count: asset.stack.count }) }}</span>
      </span>
      <span v-if="asset.kind === 'video' && shown" class="absolute inset-x-0 bottom-0 h-0.5 bg-white/25">
        <span class="block h-full bg-white transition-[width] duration-200 ease-linear" :style="{ width: `${progress * 100}%` }" />
      </span>
    </template>
  </span>
</template>
