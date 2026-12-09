<script setup lang="ts">
import 'maplibre-gl/dist/maplibre-gl.css'
import type { GeoJSONSource, LngLatBoundsLike, Map as MlMap, Marker } from 'maplibre-gl'
import type { LensMapPoint } from '~/utils/types'
import { mapMode, mapStyle, setupMapLibre, type MapMode } from '~/utils/mapStyle'

// The Lens map (MapLibre GL JS, WebGL). Photos are clustered by MapLibre's supercluster in a worker;
// each cluster or photo is a pin showing its newest photo and, for groups, how many. Thumbnails are
// fetched only for pins on screen, in batches. In "pick" mode the map chooses a location instead.
const props = withDefaults(
  defineProps<{
    points?: LensMapPoint[]
    pick?: { latitude: number; longitude: number } | null
    mode?: 'browse' | 'pick'
    compact?: boolean
  }>(),
  { points: () => [], pick: null, mode: 'browse', compact: false },
)
const emit = defineEmits<{
  visible: [ids: string[]]
  select: [ids: string[]]
  open: [id: string]
  picked: [latitude: number, longitude: number]
  ready: [mode: MapMode]
}>()
const { locale, t } = useI18n()
const colorMode = useColorMode()
const lens = useLens()

const el = ref<HTMLElement>()
const failed = ref(false)
const loading = ref(true)
let map: MlMap | null = null
let maplibre: Awaited<ReturnType<typeof setupMapLibre>> | null = null
let mode: MapMode = 'basic'
const dark = computed(() => colorMode.value === 'dark')
const thumbs = new Map<string, string | null>()
const markers = new Map<string, Marker>()
let pickMarker: Marker | null = null

function geojson() {
  return {
    type: 'FeatureCollection' as const,
    features: props.points.map((p, i) => ({
      type: 'Feature' as const,
      properties: { i, id: p[0], t: p[3] },
      geometry: { type: 'Point' as const, coordinates: [p[2], p[1]] },
    })),
  }
}

function addPhotos() {
  if (!map || props.mode !== 'browse' || map.getSource('photos')) return
  map.addSource('photos', {
    type: 'geojson',
    data: geojson(),
    cluster: true,
    clusterRadius: 56,
    clusterMaxZoom: 17,
    // The newest photo of a group is its cover (points come newest first).
    clusterProperties: { rep: ['min', ['get', 'i']] },
  })
  // An invisible layer keeps the source's tiles loaded for querySourceFeatures.
  map.addLayer({ id: 'photos-hit', type: 'circle', source: 'photos', paint: { 'circle-radius': 1, 'circle-opacity': 0 } })
}

async function build() {
  if (!el.value) return
  try {
    maplibre = await setupMapLibre()
    mode = await mapMode()
    const style = await mapStyle({ dark: dark.value, lang: locale.value, mode })
    map = new maplibre.Map({
      container: el.value,
      style,
      center: [8, 30],
      zoom: 1.3,
      minZoom: 0.6,
      maxZoom: mode === 'tiles' ? 19 : 9,
      attributionControl: { compact: true },
      dragRotate: false,
      pitchWithRotate: false,
      renderWorldCopies: true,
      cooperativeGestures: props.compact,
      locale: { 'NavigationControl.ZoomIn': t('lens.places.zoomIn'), 'NavigationControl.ZoomOut': t('lens.places.zoomOut') },
    })
    map.touchZoomRotate.disableRotation()
    if (!props.compact) {
      map.addControl(new maplibre.NavigationControl({ showCompass: false }), 'bottom-right')
      map.addControl(new maplibre.ScaleControl({ maxWidth: 110 }), 'bottom-left')
    }
    map.on('style.load', () => {
      addPhotos()
      placePick()
      refresh()
    })
    map.on('moveend', refresh)
    map.on('error', (e) => console.error('map:', e.error?.message ?? e))
    map.on('sourcedata', (e) => {
      if (e.sourceId === 'photos' && e.isSourceLoaded) refresh()
    })
    map.on('click', (e) => {
      if (props.mode === 'pick') emit('picked', round(e.lngLat.lat), round(e.lngLat.lng))
    })
    map.once('load', () => {
      // Small maps keep the attribution folded behind its (i) button.
      if (props.compact) el.value?.querySelector('.maplibregl-ctrl-attrib')?.classList.remove('maplibregl-compact-show')
      loading.value = false
      fit(false)
      emit('ready', mode)
    })
  } catch {
    failed.value = true
    loading.value = false
  }
}
const round = (v: number) => Math.round(v * 1e6) / 1e6

// --- pins ---------------------------------------------------------------------------------------------
let refreshQueued = false
function refresh() {
  if (refreshQueued) return
  refreshQueued = true
  requestAnimationFrame(() => {
    refreshQueued = false
    updatePins()
    emitVisible()
  })
}

function updatePins() {
  if (!map || !maplibre || props.mode !== 'browse' || !map.getSource('photos')) return
  const bounds = map.getBounds()
  const seen = new Set<string>()
  const wanted: { key: string; lng: number; lat: number; count: number; rep: number; cluster?: number }[] = []
  for (const f of map.querySourceFeatures('photos')) {
    const p = f.properties as { cluster?: boolean; cluster_id?: number; point_count?: number; rep?: number; i?: number }
    const key = p.cluster ? `c${p.cluster_id}` : `p${p.i}`
    if (seen.has(key)) continue
    seen.add(key)
    const [lng, lat] = (f.geometry as unknown as { coordinates: [number, number] }).coordinates
    if (!bounds.contains([lng, lat])) continue
    wanted.push({ key, lng, lat, count: p.point_count ?? 1, rep: p.cluster ? p.rep! : p.i!, cluster: p.cluster ? p.cluster_id : undefined })
    if (wanted.length >= 300) break
  }
  const keep = new Set(wanted.map((w) => w.key))
  for (const [key, m] of markers) {
    if (!keep.has(key)) {
      m.remove()
      markers.delete(key)
    }
  }
  const missing: string[] = []
  for (const w of wanted) {
    const id = props.points[w.rep]?.[0]
    if (!id) continue
    if (!thumbs.has(id)) missing.push(id)
    if (markers.has(w.key)) continue
    const node = document.createElement('button')
    node.type = 'button'
    node.className = 'lens-pin' + (w.count > 1 ? ' lens-pin-group' : '')
    node.dataset.id = id
    node.setAttribute('aria-label', w.count > 1 ? t('lens.places.group', { count: w.count }) : t('lens.places.photo'))
    const img = document.createElement('span')
    img.className = 'lens-pin-img'
    node.append(img)
    if (w.count > 1) {
      const badge = document.createElement('span')
      badge.className = 'lens-pin-count'
      badge.textContent = w.count > 999 ? `${Math.round(w.count / 100) / 10}k` : String(w.count)
      node.append(badge)
    }
    paintThumb(node, id)
    node.addEventListener('click', (e) => {
      e.stopPropagation()
      onPin(w)
    })
    markers.set(w.key, new maplibre.Marker({ element: node, anchor: 'bottom' }).setLngLat([w.lng, w.lat]).addTo(map))
  }
  if (missing.length) loadThumbs(missing)
}

function paintThumb(node: HTMLElement, id: string) {
  const url = thumbs.get(id)
  const img = node.querySelector<HTMLElement>('.lens-pin-img')
  if (img && url) img.style.backgroundImage = `url("${url}")`
}

let pending = new Set<string>()
let batchTimer: ReturnType<typeof setTimeout> | undefined
function loadThumbs(ids: string[]) {
  for (const id of ids) pending.add(id)
  clearTimeout(batchTimer)
  batchTimer = setTimeout(async () => {
    const batch = [...pending].slice(0, 200)
    pending = new Set([...pending].slice(200))
    for (const id of batch) thumbs.set(id, null)
    try {
      const { items } = await lens.views(batch)
      for (const a of items) thumbs.set(a.id, a.thumb)
    } catch {
      for (const id of batch) thumbs.delete(id)
    }
    for (const m of markers.values()) {
      const node = m.getElement()
      if (node.dataset.id) paintThumb(node, node.dataset.id)
    }
    if (pending.size) loadThumbs([])
  }, 60)
}

async function onPin(w: { lng: number; lat: number; count: number; rep: number; cluster?: number }) {
  if (!map) return
  if (w.cluster === undefined) {
    emit('open', props.points[w.rep]![0])
    return
  }
  const source = map.getSource('photos') as GeoJSONSource
  const zoom = await source.getClusterExpansionZoom(w.cluster)
  if (zoom <= map.getMaxZoom() && zoom > map.getZoom() + 0.5 && zoom <= 17) {
    map.easeTo({ center: [w.lng, w.lat], zoom: Math.min(zoom, map.getMaxZoom()), duration: 450 })
  } else {
    // Photos at the same spot: show them all.
    const leaves = await source.getClusterLeaves(w.cluster, 10_000, 0)
    emit('select', leaves.map((f) => (f.properties as { id: string }).id))
  }
}

// The gallery beside the map shows what is in view.
function emitVisible() {
  if (!map || props.mode !== 'browse') return
  const b = map.getBounds()
  const west = b.getWest()
  const east = b.getEast()
  const span = east - west
  const ids: string[] = []
  for (const p of props.points) {
    if (p[1] < b.getSouth() || p[1] > b.getNorth()) continue
    if (span < 360) {
      // Longitudes of the view may run past ±180 (world copies).
      const lon = ((((p[2] - west) % 360) + 360) % 360) + west
      if (lon > east) continue
    }
    ids.push(p[0])
  }
  emit('visible', ids)
}

// --- view ---------------------------------------------------------------------------------------------
function fit(animate = true) {
  if (!map) return
  if (props.mode === 'pick') {
    const zoom = mode === 'tiles' ? (props.compact ? 11 : 12) : props.compact ? 4.5 : 6
    if (props.pick) map.jumpTo({ center: [props.pick.longitude, props.pick.latitude], zoom: Math.max(props.compact ? 0 : map.getZoom(), zoom) })
    return
  }
  if (!props.points.length) return
  let s = 90
  let n = -90
  let w = 180
  let e = -180
  for (const p of props.points) {
    s = Math.min(s, p[1])
    n = Math.max(n, p[1])
    w = Math.min(w, p[2])
    e = Math.max(e, p[2])
  }
  const bounds: LngLatBoundsLike = [
    [w, s],
    [e, n],
  ]
  map.fitBounds(bounds, { padding: props.compact ? 24 : 72, maxZoom: mode === 'tiles' ? 13 : 5.5, animate, duration: animate ? 600 : 0 })
}

function flyTo(lat: number, lon: number, zoom = 11) {
  map?.flyTo({ center: [lon, lat], zoom: Math.min(zoom, map.getMaxZoom()), speed: 1.6 })
}
function fitBox(south: number, west: number, north: number, east: number) {
  map?.fitBounds(
    [
      [west, south],
      [east, north],
    ],
    { padding: 72, maxZoom: mode === 'tiles' ? 14 : 8, duration: 600 },
  )
}
function resize() {
  map?.resize()
}
defineExpose({ flyTo, fitBox, fit, resize })

function placePick() {
  if (!map || !maplibre || props.mode !== 'pick') return
  pickMarker?.remove()
  pickMarker = null
  if (!props.pick) return
  const node = document.createElement('div')
  node.className = 'lens-pick'
  pickMarker = new maplibre.Marker({ element: node, anchor: 'bottom', draggable: true }).setLngLat([props.pick.longitude, props.pick.latitude]).addTo(map)
  pickMarker.on('dragend', () => {
    const p = pickMarker!.getLngLat()
    emit('picked', round(p.lat), round(p.lng))
  })
}

watch(
  () => props.points,
  () => {
    const source = map?.getSource('photos') as GeoJSONSource | undefined
    if (!source) return
    source.setData(geojson())
    for (const m of markers.values()) m.remove()
    markers.clear()
    fit()
  },
)
watch(() => props.pick, () => {
  placePick()
  if (props.pick && map && !map.getBounds().contains([props.pick.longitude, props.pick.latitude])) fit()
})
// Theme and language change the style; photos and the picked point are added again on style.load.
watch([dark, locale], async () => {
  if (!map) return
  for (const m of markers.values()) m.remove()
  markers.clear()
  map.setStyle(await mapStyle({ dark: dark.value, lang: locale.value, mode }), { diff: false })
})

let observer: ResizeObserver | null = null
onMounted(() => {
  build()
  if (el.value) {
    observer = new ResizeObserver(() => map?.resize())
    observer.observe(el.value)
  }
})
onBeforeUnmount(() => {
  observer?.disconnect()
  clearTimeout(batchTimer)
  for (const m of markers.values()) m.remove()
  pickMarker?.remove()
  map?.remove()
  map = null
})
</script>

<template>
  <div class="relative size-full overflow-hidden" :class="dark ? 'bg-[#0d1722]' : 'bg-[#d7e6f2]'">
    <div ref="el" class="lens-map size-full" role="region" :aria-label="$t('lens.places.mapRegion')" />
    <div v-if="loading" class="pointer-events-none absolute inset-0 grid place-items-center" role="status">
      <UIcon name="i-lucide-loader-circle" class="size-6 animate-spin text-(--ui-text-muted)" />
      <span class="sr-only">{{ $t('common.loading') }}</span>
    </div>
    <div v-if="failed" class="absolute inset-0 grid place-items-center p-6 text-center text-sm text-(--ui-text-muted)">
      <div>
        <UIcon name="i-lucide-map-off" class="mx-auto size-7" />
        <p class="mt-2">{{ $t('lens.places.mapFailed') }}</p>
      </div>
    </div>
  </div>
</template>

<style>
.lens-map .maplibregl-ctrl-attrib {
  font-size: 11px;
}
.lens-pin {
  position: relative;
  display: block;
  width: 52px;
  height: 52px;
  padding: 3px;
  border-radius: 14px;
  background: white;
  box-shadow: 0 6px 18px -6px rgb(0 0 0 / 0.45), 0 0 0 1px rgb(0 0 0 / 0.06);
  cursor: pointer;
  transition: transform 160ms cubic-bezier(0.2, 0.8, 0.2, 1);
  transform-origin: 50% 100%;
}
.lens-pin::after {
  content: '';
  position: absolute;
  left: 50%;
  bottom: -6px;
  width: 12px;
  height: 12px;
  background: white;
  transform: translateX(-50%) rotate(45deg);
  border-radius: 2px;
  z-index: -1;
}
.lens-pin:hover,
.lens-pin:focus-visible {
  transform: scale(1.08);
  z-index: 2;
  outline: none;
}
.lens-pin:focus-visible {
  box-shadow: 0 0 0 3px var(--ui-primary);
}
.lens-pin-group {
  width: 60px;
  height: 60px;
}
.lens-pin-img {
  display: block;
  width: 100%;
  height: 100%;
  border-radius: 11px;
  background: var(--ui-bg-elevated) center / cover no-repeat;
}
.lens-pin-count {
  position: absolute;
  top: -8px;
  inset-inline-end: -8px;
  min-width: 22px;
  height: 22px;
  padding: 0 6px;
  border-radius: 999px;
  background: var(--ui-primary);
  color: white;
  font: 600 11px/22px var(--font-sans, system-ui);
  text-align: center;
  box-shadow: 0 0 0 2px white;
  font-variant-numeric: tabular-nums;
}
.dark .lens-pin,
.dark .lens-pin::after {
  background: #1f2a37;
}
.dark .lens-pin-count {
  box-shadow: 0 0 0 2px #1f2a37;
}
.lens-pick {
  width: 30px;
  height: 30px;
  border-radius: 50% 50% 50% 0;
  background: var(--ui-primary);
  transform: rotate(-45deg);
  box-shadow: 0 4px 12px -2px rgb(0 0 0 / 0.5), inset 0 0 0 8px rgb(255 255 255 / 0.9);
  cursor: grab;
}
</style>
