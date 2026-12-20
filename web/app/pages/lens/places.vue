<script setup lang="ts">
import type { GeoPlace, LensAsset, LensMapPoint, LensPlaceCollections, LensPlaces } from '~/utils/types'
import type { MapMode } from '~/utils/mapStyle'

// Places: the library on a world map (MapLibre, tiles from this server), with a gallery of what is in
// view, countries and places, filters and location search. Photos without a location are counted and
// one click away from being given one.
definePageMeta({ layout: 'app' })
const { t, locale } = useI18n()
useHead({ title: () => `${t('lens.nav.places')} · ${t('apps.lens.name')}` })
const lens = useLens()
const placeName = usePlaceName()
const f = useFormat()
const route = useRoute()
const router = useRouter()

const data = ref<LensPlaces | null>(null)
const collections = ref<LensPlaceCollections | null>(null)
const failed = ref(false)
const mode = ref<MapMode | null>(null)
async function load() {
  try {
    const [p, c] = await Promise.all([lens.places(), lens.placeCollections()])
    data.value = p
    collections.value = c
    failed.value = false
  } catch {
    failed.value = true
  }
}
onMounted(load)
watch(lens.revision, load)
watch(locale, load) // place names come in the interface language

// --- filters (in the URL, so places can be linked) -------------------------------------------------------
const country = computed(() => (typeof route.query.country === 'string' ? route.query.country : ''))
// A place is its stable key ("CC|region|name" of the stored names), the same in every language; an older
// link may still give its name.
const city = computed(() => (typeof route.query.place === 'string' ? route.query.place : ''))
function setFilter(patch: { country?: string; place?: string }) {
  const query: Record<string, string> = {}
  for (const [k, v] of Object.entries({ ...route.query, ...patch })) if (typeof v === 'string' && v) query[k] = v
  router.replace({ query })
}
const regionNames = computed(() => {
  try {
    return new Intl.DisplayNames([locale.value], { type: 'region' })
  } catch {
    return null
  }
})
const countryName = (cc: string) => (cc && regionNames.value?.of(cc.toUpperCase())) || cc
const points = computed<LensMapPoint[]>(() => {
  const all = data.value?.points ?? []
  if (!country.value && !city.value) return all
  const places = data.value!.places
  return all.filter((p) => {
    const [name, , cc, key] = places[p[4]] ?? ['', '', '', '']
    return (!country.value || cc === country.value) && (!city.value || key === city.value || (!city.value.includes('|') && name === city.value))
  })
})
const ALL = '*' // select items need a non-empty value
const countryItems = computed(() => [
  { label: t('lens.places.allCountries'), value: ALL },
  ...(collections.value?.countries ?? []).map((c) => ({ label: `${countryName(c.country)} (${c.count})`, value: c.country })),
])
const cityItems = computed(() => [
  { label: t('lens.places.allPlaces'), value: ALL },
  ...(collections.value?.cities ?? [])
    .filter((c) => !country.value || c.country === country.value)
    .map((c) => ({ label: `${c.name} (${c.count})`, value: c.key })),
])

// --- the gallery beside the map ---------------------------------------------------------------------------
const tab = ref<'view' | 'countries' | 'places'>('view')
const inView = ref<string[]>([])
const chosen = ref<string[] | null>(null) // photos of one spot (a group the map cannot split)
const shownIds = computed(() => chosen.value ?? inView.value)
const PAGE = 60
const limit = ref(PAGE)
const items = ref<LensAsset[]>([])
const cache = new Map<string, LensAsset>()
let generation = 0
async function fill() {
  const mine = ++generation
  const ids = shownIds.value.slice(0, limit.value)
  const missing = ids.filter((id) => !cache.has(id))
  for (let i = 0; i < missing.length; i += 200) {
    const { items: got } = await lens.views(missing.slice(i, i + 200)).catch(() => ({ items: [] as LensAsset[] }))
    for (const a of got) cache.set(a.id, a)
  }
  if (mine === generation) items.value = ids.map((id) => cache.get(id)).filter((a): a is LensAsset => !!a)
}
let fillTimer: ReturnType<typeof setTimeout> | undefined
watch(shownIds, () => {
  limit.value = PAGE
  clearTimeout(fillTimer)
  fillTimer = setTimeout(fill, 120) // panning fires many updates; fetch once it settles
})
watch(limit, fill)
watch(lens.revision, () => {
  cache.clear()
  fill()
})
const sentinel = ref<HTMLElement>()
const panel = ref<HTMLElement | null>(null)
useIntersection(sentinel, () => {
  if (limit.value < shownIds.value.length) limit.value += PAGE
})

const viewing = ref<LensAsset | null>(null)
async function openAsset(id: string) {
  if (!cache.has(id)) {
    const { items: got } = await lens.views([id]).catch(() => ({ items: [] as LensAsset[] }))
    for (const a of got) cache.set(a.id, a)
  }
  const a = cache.get(id)
  if (a) viewing.value = a
}
function onSelect(ids: string[]) {
  chosen.value = ids
  tab.value = 'view'
}

// --- map, search, full screen ---------------------------------------------------------------------------
const mapRef = ref<{ flyTo: (lat: number, lon: number, zoom?: number) => void; fit: () => void; resize: () => void } | null>(null)
const query = ref('')
const world = ref<GeoPlace[]>([])
const searchOpen = ref(false)
const active = ref(0)
let searchTimer: ReturnType<typeof setTimeout> | undefined
watch(query, (q) => {
  clearTimeout(searchTimer)
  active.value = 0
  if (q.trim().length < 2) {
    world.value = []
    return
  }
  searchTimer = setTimeout(async () => {
    world.value = (await lens.searchPlaces(q.trim()).catch(() => ({ places: [] }))).places
  }, 180)
})
const mine = computed(() => {
  const q = query.value.trim().toLocaleLowerCase()
  if (q.length < 2) return []
  // Shown or stored name: "Genève" and "Geneva" both find it.
  const own = (collections.value?.cities ?? []).filter((c) => `${c.name} ${c.original_name ?? ''}`.toLocaleLowerCase().includes(q)).slice(0, 5)
  const lands = (collections.value?.countries ?? []).filter((c) => countryName(c.country).toLocaleLowerCase().includes(q)).slice(0, 3)
  return [
    ...lands.map((c) => ({ key: `c:${c.country}`, label: countryName(c.country), hint: t('lens.places.yourPhotos', { count: c.count }), icon: 'i-lucide-flag', act: () => setFilter({ country: c.country, place: '' }) })),
    ...own.map((c) => ({ key: `p:${c.key}`, label: placeName(c), hint: t('lens.places.yourPhotos', { count: c.count }), icon: 'i-lucide-images', act: () => (setFilter({ country: c.country, place: c.key })) })),
  ]
})
const results = computed(() => [
  ...mine.value,
  ...world.value.map((p) => ({ key: `w:${p.id}`, label: placeName({ name: p.name, region: p.region || null, country: p.country }), hint: p.population ? t('lens.places.population', { count: f.number(p.population) }) : '', icon: 'i-lucide-map-pin', act: () => mapRef.value?.flyTo(p.latitude, p.longitude, 11) })),
])
function choose(i: number) {
  const r = results.value[i]
  if (!r) return
  r.act()
  searchOpen.value = false
  query.value = ''
}
function closeSearchSoon() {
  setTimeout(() => (searchOpen.value = false), 150)
}
function onSearchKey(e: KeyboardEvent) {
  if (e.key === 'ArrowDown') (e.preventDefault(), (active.value = Math.min(results.value.length - 1, active.value + 1)))
  else if (e.key === 'ArrowUp') (e.preventDefault(), (active.value = Math.max(0, active.value - 1)))
  else if (e.key === 'Enter') (e.preventDefault(), choose(active.value))
  else if (e.key === 'Escape') searchOpen.value = false
}

const stage = ref<HTMLElement>()
const full = ref(false)
async function toggleFull() {
  if (!full.value) {
    full.value = true
    if (stage.value?.requestFullscreen) await stage.value.requestFullscreen().catch(() => undefined)
  } else {
    full.value = false
    if (document.fullscreenElement) await document.exitFullscreen().catch(() => undefined)
  }
  nextTick(() => mapRef.value?.resize())
}
function onFullscreenChange() {
  if (!document.fullscreenElement && full.value) {
    full.value = false
    nextTick(() => mapRef.value?.resize())
  }
}
onMounted(() => document.addEventListener('fullscreenchange', onFullscreenChange))
onBeforeUnmount(() => document.removeEventListener('fullscreenchange', onFullscreenChange))

const counts = computed(() => data.value?.counts)
const filtered = computed(() => !!country.value || !!city.value)
</script>

<template>
  <LensGate>
    <LensFrame>
      <template #toolbar>
        <div class="me-auto min-w-0">
          <h1>{{ $t('lens.nav.places') }}</h1>
          <p v-if="counts" class="truncate text-xs text-(--ui-text-muted)">
            {{ $t('lens.places.located', { count: counts.located }) }}
            <template v-if="counts.unlocated">
              ·
              <NuxtLink :to="{ path: '/lens/search', query: { location: 'without' } }" class="underline-offset-2 hover:underline">{{ $t('lens.places.unlocated', { count: counts.unlocated }) }}</NuxtLink>
            </template>
          </p>
        </div>
        <UButton :icon="full ? 'i-lucide-minimize' : 'i-lucide-maximize'" color="neutral" variant="ghost" :aria-label="full ? $t('lens.places.exitFullScreen') : $t('lens.places.fullScreen')" @click="toggleFull" />
      </template>

      <div v-if="failed" class="py-24 text-center">
        <p class="text-sm text-(--ui-text-muted)">{{ $t('common.unavailable') }}</p>
        <UButton class="mt-4" color="neutral" variant="outline" icon="i-lucide-rotate-ccw" @click="load">{{ $t('common.retry') }}</UButton>
      </div>
      <div v-else-if="!data" class="flex justify-center py-24" role="status"><UIcon name="i-lucide-loader-circle" class="size-6 animate-spin text-(--ui-text-muted)" /><span class="sr-only">{{ $t('common.loading') }}</span></div>
      <div v-else-if="!data.points.length" class="grid place-items-center py-24 text-center">
        <span class="grid size-16 place-items-center rounded-2xl bg-(--ui-bg-elevated)"><UIcon name="i-lucide-map" class="size-7 text-(--ui-text-muted)" /></span>
        <p class="mt-4 font-medium text-(--ui-text-highlighted)">{{ $t('lens.places.emptyTitle') }}</p>
        <p class="mt-1 max-w-sm text-sm text-(--ui-text-muted)">{{ $t('lens.places.emptyHint') }}</p>
        <UButton v-if="counts?.unlocated" class="mt-5" color="neutral" variant="outline" icon="i-lucide-map-pin-plus" :to="{ path: '/lens/search', query: { location: 'without' } }">{{ $t('lens.places.addLocations') }}</UButton>
      </div>

      <div
        v-else
        ref="stage"
        class="grid gap-3 bg-(--ui-bg) lg:grid-cols-[minmax(0,1fr)_22rem] 2xl:grid-cols-[minmax(0,1fr)_26rem]"
        :class="full ? 'fixed inset-0 z-50 p-0 lg:gap-0' : ''"
      >
        <!-- Map with its search and filters -->
        <div class="relative overflow-hidden ring-1 ring-(--ui-border)" :class="full ? 'h-[60dvh] lg:h-dvh' : 'h-[58dvh] rounded-xl lg:h-[calc(100dvh-9.5rem)]'">
          <LensMap ref="mapRef" :points="points" @visible="(ids: string[]) => { inView = ids; chosen = null }" @select="onSelect" @open="openAsset" @ready="(m: MapMode) => (mode = m)" />
          <div class="pointer-events-none absolute inset-x-3 top-3 flex flex-wrap items-start gap-2">
            <div class="pointer-events-auto relative w-full sm:w-80">
              <UInput
                v-model="query"
                icon="i-lucide-search"
                class="w-full shadow-lg"
                :placeholder="$t('lens.places.searchPlaceholder')"
                :aria-label="$t('lens.places.search')"
                role="combobox"
                :aria-expanded="searchOpen && results.length > 0"
                aria-controls="place-results"
                autocomplete="off"
                @focus="searchOpen = true"
                @blur="closeSearchSoon"
                @keydown="onSearchKey"
              />
              <ul
                v-if="searchOpen && results.length"
                id="place-results"
                role="listbox"
                class="absolute inset-x-0 top-full z-10 mt-1 max-h-80 overflow-y-auto rounded-lg bg-(--ui-bg) p-1 shadow-xl ring-1 ring-(--ui-border)"
              >
                <li
                  v-for="(r, i) in results"
                  :key="r.key"
                  role="option"
                  :aria-selected="i === active"
                  class="flex cursor-pointer items-center gap-2.5 rounded-md px-2.5 py-2 text-sm"
                  :class="i === active ? 'bg-(--ui-bg-elevated)' : ''"
                  @mousedown.prevent="choose(i)"
                  @mousemove="active = i"
                >
                  <UIcon :name="r.icon" class="size-4 shrink-0 text-(--ui-text-muted)" />
                  <span class="min-w-0 flex-1 truncate text-(--ui-text-highlighted)">{{ r.label }}</span>
                  <span class="shrink-0 text-xs text-(--ui-text-dimmed)">{{ r.hint }}</span>
                </li>
              </ul>
            </div>
            <div class="pointer-events-auto flex gap-2">
              <USelect :model-value="country || ALL" :items="countryItems" size="md" class="w-44 shadow-lg" :aria-label="$t('lens.places.country')" @update:model-value="(v: string) => setFilter({ country: v === ALL ? '' : v, place: '' })" />
              <USelect v-if="cityItems.length > 2" :model-value="city || ALL" :items="cityItems" size="md" class="w-44 shadow-lg" :aria-label="$t('lens.places.place')" @update:model-value="(v: string) => setFilter({ place: v === ALL ? '' : v })" />
              <UButton v-if="filtered" icon="i-lucide-x" color="neutral" variant="solid" class="shadow-lg" :aria-label="$t('lens.places.clearFilters')" @click="setFilter({ country: '', place: '' })" />
            </div>
          </div>
          <p v-if="mode === 'basic'" class="pointer-events-none absolute bottom-9 start-3 max-w-xs rounded-md bg-(--ui-bg)/85 px-2 py-1 text-[11px] text-(--ui-text-muted) shadow backdrop-blur">
            {{ $t('lens.places.basicMap') }}
          </p>
        </div>

        <!-- Gallery: what is on the map, countries and places -->
        <aside class="flex min-h-0 flex-col overflow-hidden bg-(--ui-bg) ring-1 ring-(--ui-border)" :class="full ? 'lg:h-dvh' : 'rounded-xl lg:h-[calc(100dvh-9.5rem)]'" :aria-label="$t('lens.places.gallery')">
          <div class="flex items-center gap-1 border-b border-(--ui-border) p-1.5" role="tablist">
            <UButton
              v-for="k in (['view', 'countries', 'places'] as const)"
              :key="k"
              role="tab"
              :aria-selected="tab === k"
              size="sm"
              :color="tab === k ? 'primary' : 'neutral'"
              :variant="tab === k ? 'soft' : 'ghost'"
              class="flex-1 justify-center"
              @click="tab = k"
            >
              {{ k === 'view' ? $t('lens.places.inView', { count: shownIds.length }) : k === 'countries' ? $t('lens.places.countries') : $t('lens.places.places') }}
            </UButton>
          </div>
          <div ref="panel" class="min-h-0 flex-1 overflow-y-auto p-2">
            <template v-if="tab === 'view'">
              <div v-if="chosen" class="mb-2 flex items-center gap-2 px-1 text-xs text-(--ui-text-muted)">
                <UIcon name="i-lucide-map-pin" class="size-3.5" />
                <span class="flex-1">{{ $t('lens.places.samePlace', { count: chosen.length }) }}</span>
                <UButton size="xs" color="neutral" variant="ghost" icon="i-lucide-x" :aria-label="$t('common.close')" @click="chosen = null" />
              </div>
              <p v-if="!shownIds.length" class="px-2 py-10 text-center text-sm text-(--ui-text-muted)">{{ $t('lens.places.nothingInView') }}</p>
              <LensJustifiedGrid
                v-else
                :items="items"
                :container="panel"
                :row-height="112"
                :selectable="false"
                :label="$t('lens.places.inView', { count: shownIds.length })"
                @open="(a: LensAsset) => (viewing = a)"
              />
              <div ref="sentinel" class="h-6" />
            </template>
            <ul v-else-if="tab === 'countries'" class="space-y-0.5">
              <li v-for="c in collections?.countries ?? []" :key="c.country">
                <button type="button" class="flex w-full items-center gap-3 rounded-lg p-1.5 text-start hover:bg-(--ui-bg-elevated)" :class="country === c.country ? 'bg-(--ui-bg-elevated)' : ''" @click="setFilter({ country: country === c.country ? '' : c.country, place: '' })">
                  <span class="size-12 shrink-0 overflow-hidden rounded-md bg-(--ui-bg-elevated)"><img v-if="c.thumb" :src="c.thumb" alt="" loading="lazy" class="size-full object-cover"></span>
                  <span class="min-w-0 flex-1">
                    <span class="block truncate text-sm font-medium text-(--ui-text-highlighted)">{{ countryName(c.country) }}</span>
                    <span class="block text-xs text-(--ui-text-muted)">{{ $t('lens.count', { count: c.count }) }}</span>
                  </span>
                </button>
              </li>
            </ul>
            <ul v-else class="space-y-0.5">
              <li v-for="c in (collections?.cities ?? []).filter((x) => !country || x.country === country)" :key="c.key">
                <button type="button" class="flex w-full items-center gap-3 rounded-lg p-1.5 text-start hover:bg-(--ui-bg-elevated)" :class="city === c.key ? 'bg-(--ui-bg-elevated)' : ''" @click="setFilter({ country: c.country, place: city === c.key ? '' : c.key })">
                  <span class="size-12 shrink-0 overflow-hidden rounded-md bg-(--ui-bg-elevated)"><img v-if="c.thumb" :src="c.thumb" alt="" loading="lazy" class="size-full object-cover"></span>
                  <span class="min-w-0 flex-1">
                    <span class="block truncate text-sm font-medium text-(--ui-text-highlighted)">{{ c.name }}</span>
                    <span class="block truncate text-xs text-(--ui-text-muted)">{{ [sameRegion(c) ? null : c.region, countryName(c.country)].filter(Boolean).join(', ') }} · {{ $t('lens.count', { count: c.count }) }}</span>
                  </span>
                </button>
              </li>
            </ul>
          </div>
          <p class="border-t border-(--ui-border) px-3 py-2 text-[11px] text-(--ui-text-dimmed)">{{ $t('lens.places.attribution') }}</p>
        </aside>
      </div>

      <LensViewer
        v-if="viewing"
        :asset="viewing"
        :list="items"
        view="timeline"
        :album-id="null"
        @close="viewing = null"
        @navigate="(a: LensAsset) => (viewing = a)"
        @changed="lens.changed()"
        @near-end="limit += PAGE"
      />
    </LensFrame>
  </LensGate>
</template>
