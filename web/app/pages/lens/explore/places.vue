<script setup lang="ts">
import type { LensPlaceCard } from '~/utils/types'

// All places of the library (as Immich's Places page): one grid ordered by name, or grouped by country
// with collapsible sections; search by place, region or country; a country filter. Places are told apart
// by country, region and name together, so two Saint-Juliens stay two places.
definePageMeta({ layout: 'app' })
const { t, locale } = useI18n()
useHead({ title: () => `${t('lens.explore.places')} · ${t('apps.lens.name')}` })
const lens = useLens()
const countryName = useCountryName()
const places = ref<LensPlaceCard[] | null>(null)
const failed = ref(false)
async function load() {
  try {
    places.value = (await lens.placesDirectory()).places
    failed.value = false
  } catch {
    failed.value = true
  }
}
onMounted(load)
watch(locale, load) // names come in the interface language

const grouping = useCookie<'none' | 'country'>('cloudy_lens_places_group', { default: () => 'none', sameSite: 'strict', maxAge: 60 * 60 * 24 * 365 })
const query = ref('')
const country = ref<string | undefined>()
const collator = computed(() => new Intl.Collator(locale.value, { sensitivity: 'base' }))
const fold = (s: string) => s.normalize('NFD').replace(/[̀-ͯ]/g, '').toLowerCase()
const shown = computed(() => {
  const q = fold(query.value.trim())
  return (places.value ?? [])
    .filter((p) => !country.value || (p.country || '-') === country.value)
    .filter((p) => !q || fold(`${p.name} ${p.region} ${p.original_name ?? ''} ${p.original_region ?? ''} ${countryName(p.country)} ${p.country}`).includes(q))
    .sort((a, b) => collator.value.compare(a.name, b.name) || collator.value.compare(a.region, b.region))
})
const countries = computed(() => {
  const counts = new Map<string, number>()
  for (const p of places.value ?? []) counts.set(p.country || '-', (counts.get(p.country || '-') ?? 0) + 1)
  return [...counts.entries()].map(([code, n]) => ({ value: code, label: `${countryName(code)} (${n})`, name: countryName(code) })).sort((a, b) => collator.value.compare(a.name, b.name))
})
const groups = computed(() => {
  const map = new Map<string, LensPlaceCard[]>()
  for (const p of shown.value) {
    const key = p.country || '-'
    if (!map.has(key)) map.set(key, [])
    map.get(key)!.push(p)
  }
  return [...map.entries()].map(([code, list]) => ({ code, name: countryName(code), places: list })).sort((a, b) => collator.value.compare(a.name, b.name))
})
const collapsed = ref(new Set<string>())
function toggleGroup(code: string) {
  const next = new Set(collapsed.value)
  if (next.has(code)) next.delete(code)
  else next.add(code)
  collapsed.value = next
}
const allCollapsed = computed(() => groups.value.length > 0 && groups.value.every((g) => collapsed.value.has(g.code)))
function setAll(closed: boolean) {
  collapsed.value = closed ? new Set(groups.value.map((g) => g.code)) : new Set()
}
function back() {
  if (window.history.state?.back) useRouter().back()
  else navigateTo('/lens/explore')
}
</script>

<template>
  <LensGate>
    <LensFrame>
      <template #toolbar>
        <UButton icon="i-lucide-arrow-left" color="neutral" variant="ghost" class="rtl:rotate-180" :aria-label="$t('common.back')" @click="back" />
        <div class="me-auto min-w-0">
          <h1 class="truncate">{{ $t('lens.explore.places') }}</h1>
          <p v-if="places" class="truncate text-xs text-(--ui-text-muted)">{{ $t('lens.explore.placesCount', { count: places.length }) }}</p>
        </div>
        <UButton to="/lens/places" icon="i-lucide-map" color="neutral" variant="ghost" class="hidden sm:inline-flex">{{ $t('lens.nav.map') }}</UButton>
      </template>
      <div class="mb-4 flex flex-wrap items-center gap-2">
        <UInput v-model="query" icon="i-lucide-search" class="w-full sm:w-72" :placeholder="$t('lens.explore.findPlace')" :aria-label="$t('lens.explore.findPlace')" />
        <USelectMenu v-model="country" value-key="value" :items="countries" :placeholder="$t('lens.search.country')" :aria-label="$t('lens.search.country')" class="w-full sm:w-56" />
        <UButton v-if="country" size="sm" color="neutral" variant="ghost" icon="i-lucide-x" :aria-label="$t('lens.search.removeFilter')" @click="country = undefined" />
        <div class="ms-auto inline-flex rounded-lg bg-(--ui-bg-elevated) p-0.5" role="radiogroup" :aria-label="$t('lens.explore.grouping')">
          <button v-for="g in (['none', 'country'] as const)" :key="g" type="button" role="radio" :aria-checked="grouping === g" class="rounded-md px-3 py-1.5 text-sm outline-none focus-visible:ring-2 focus-visible:ring-(--ui-primary)" :class="grouping === g ? 'bg-(--ui-bg) font-medium shadow-sm' : 'text-(--ui-text-muted)'" @click="grouping = g">
            {{ $t(g === 'none' ? 'lens.explore.noGrouping' : 'lens.explore.byCountry') }}
          </button>
        </div>
        <UButton v-if="grouping === 'country' && groups.length > 1" size="sm" color="neutral" variant="ghost" :icon="allCollapsed ? 'i-lucide-chevrons-up-down' : 'i-lucide-chevrons-down-up'" @click="setAll(!allCollapsed)">
          {{ allCollapsed ? $t('lens.explore.expandAll') : $t('lens.explore.collapseAll') }}
        </UButton>
      </div>

      <div v-if="failed && !places" class="py-24 text-center">
        <p class="text-sm text-(--ui-text-muted)">{{ $t('common.unavailable') }}</p>
        <UButton class="mt-4" color="neutral" variant="outline" icon="i-lucide-rotate-ccw" @click="load">{{ $t('common.retry') }}</UButton>
      </div>
      <div v-else-if="!places" class="grid grid-cols-[repeat(auto-fill,minmax(9rem,1fr))] gap-2" role="status">
        <USkeleton v-for="n in 12" :key="n" class="aspect-square rounded-xl" />
      </div>
      <div v-else-if="!shown.length" class="grid place-items-center py-20 text-center">
        <span class="grid size-14 place-items-center rounded-2xl bg-(--ui-bg-elevated)"><UIcon name="i-lucide-map-pin" class="size-6 text-(--ui-text-muted)" /></span>
        <p class="mt-3 font-medium text-(--ui-text-highlighted)">{{ places.length ? $t('lens.explore.noPlaceMatch') : $t('lens.explore.noPlaces') }}</p>
      </div>
      <ul v-else-if="grouping === 'none'" class="grid grid-cols-[repeat(auto-fill,minmax(8.5rem,1fr))] gap-2 sm:grid-cols-[repeat(auto-fill,minmax(10rem,1fr))]">
        <li v-for="p in shown" :key="p.key" class="[content-visibility:auto] [contain-intrinsic-size:auto_10rem]"><LensPlaceCard :place="p" show-country /></li>
      </ul>
      <div v-else class="space-y-6">
        <section v-for="g in groups" :key="g.code" :aria-labelledby="`country-${g.code}`">
          <h2 :id="`country-${g.code}`">
            <button type="button" class="flex w-full items-center gap-2 rounded-md py-1 text-start outline-none focus-visible:ring-2 focus-visible:ring-(--ui-primary)" :aria-expanded="!collapsed.has(g.code)" @click="toggleGroup(g.code)">
              <UIcon name="i-lucide-chevron-down" class="size-4 text-(--ui-text-muted) transition-transform" :class="collapsed.has(g.code) ? '-rotate-90 rtl:rotate-90' : ''" />
              <span class="text-base font-medium text-(--ui-text-highlighted)">{{ g.name }}</span>
              <span class="text-sm tabular-nums text-(--ui-text-muted)">{{ $t('lens.explore.placesCount', { count: g.places.length }) }}</span>
            </button>
          </h2>
          <ul v-show="!collapsed.has(g.code)" class="mt-2 grid grid-cols-[repeat(auto-fill,minmax(8.5rem,1fr))] gap-2 sm:grid-cols-[repeat(auto-fill,minmax(10rem,1fr))]">
            <li v-for="p in g.places" :key="p.key" class="[content-visibility:auto] [contain-intrinsic-size:auto_10rem]"><LensPlaceCard :place="p" /></li>
          </ul>
        </section>
      </div>
    </LensFrame>
  </LensGate>
</template>
