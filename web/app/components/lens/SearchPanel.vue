<script setup lang="ts">
import type { LensSearchFilters, LensSearchMode } from '~/utils/types'

// The advanced search panel (as in Immich): how the words are read, then people, dates, places and media,
// and camera and library filters behind "Advanced". It edits a draft; Search applies it. Options come from
// the caller's own library, so nothing is offered that would find nothing.
const draft = defineModel<LensSearchFilters>({ required: true })
const emit = defineEmits<{ submit: []; clear: [] }>()
const { t } = useI18n()
const { options, load } = useSearchOptions()
const countryName = useCountryName()
onMounted(() => load())

function set(patch: Partial<Record<keyof LensSearchFilters, string | undefined>>) {
  const next: Record<string, string> = { ...(draft.value as Record<string, string>) }
  for (const [k, v] of Object.entries(patch)) (v ? (next[k] = v) : delete next[k])
  draft.value = next as LensSearchFilters
}

// --- search type -------------------------------------------------------------------------------------
const MODES: { value: LensSearchMode; icon: string }[] = [
  { value: 'context', icon: 'i-lucide-sparkles' },
  { value: 'filename', icon: 'i-lucide-file' },
  { value: 'description', icon: 'i-lucide-text' },
  { value: 'path', icon: 'i-lucide-folder' },
  { value: 'ocr', icon: 'i-lucide-scan-text' },
]
const mode = computed(() => draft.value.mode ?? 'context')
const available = (m: LensSearchMode) => {
  if (m === 'filename' || m === 'metadata') return true
  return options.value ? options.value.modes[m] : m === 'context'
}

// --- people ------------------------------------------------------------------------------------------
const peopleQuery = ref('')
const chosenPeople = computed(() => (draft.value.people ? draft.value.people.split(',') : []))
const peopleList = computed(() => {
  const q = peopleQuery.value.trim().toLowerCase()
  const all = options.value?.people ?? []
  const named = all.filter((p) => p.name)
  const list = q ? named.filter((p) => p.name.toLowerCase().includes(q)) : named
  return list.slice(0, 40)
})
function togglePerson(id: string) {
  const ids = new Set(chosenPeople.value)
  if (ids.has(id)) ids.delete(id)
  else ids.add(id)
  set({ people: [...ids].join(',') || undefined, people_match: ids.size > 1 ? draft.value.people_match : undefined })
}
const personName = (id: string) => options.value?.people.find((p) => p.id === id)?.name || t('lens.people.unnamed')

// --- places (country → region → city) ---------------------------------------------------------------
const places = computed(() => options.value?.places ?? [])
const countries = computed(() => {
  const counts = new Map<string, number>()
  for (const p of places.value) counts.set(p.country || '-', (counts.get(p.country || '-') ?? 0) + p.count)
  return [...counts.entries()].map(([code, count]) => ({ value: code, label: `${countryName(code)} (${count})`, name: countryName(code) })).sort((a, b) => a.name.localeCompare(b.name))
})
const regions = computed(() => {
  const counts = new Map<string, number>()
  const labels = new Map<string, string>()
  for (const p of places.value) {
    if ((p.country || '-') !== (draft.value.country ?? '') || !p.region) continue
    counts.set(p.region, (counts.get(p.region) ?? 0) + p.count)
    labels.set(p.region, p.region_label || p.region)
  }
  // Values are the stored names (what the filter matches); labels are in the interface language.
  return [...counts.entries()].map(([r, c]) => ({ value: r, name: labels.get(r)!, label: `${labels.get(r)} (${c})` })).sort((a, b) => a.name.localeCompare(b.name))
})
const cities = computed(() =>
  places.value
    .filter((p) => p.name && (!draft.value.country || (p.country || '-') === draft.value.country) && (!draft.value.region || p.region === draft.value.region))
    .map((p) => ({ value: `${p.country}|${p.region}|${p.name}`, name: p.label || p.name, label: `${p.label || p.name}${p.region && p.region !== p.name ? `, ${p.region_label || p.region}` : ''}${draft.value.country ? '' : ` · ${countryName(p.country)}`} (${p.count})` }))
    .sort((a, b) => a.name.localeCompare(b.name)),
)
function setCity(key: string | undefined) {
  if (!key) return set({ city: undefined })
  const [country, region, name] = key.split('|')
  set({ country: country || '-', region: region || undefined, city: name })
}
const cityKey = computed(() => (draft.value.city ? `${draft.value.country === '-' ? '' : (draft.value.country ?? '')}|${draft.value.region ?? ''}|${draft.value.city}` : undefined))

// --- dates ---------------------------------------------------------------------------------------------
const years = computed(() => {
  const first = options.value?.dates.first ? new Date(options.value.dates.first).getFullYear() : new Date().getFullYear()
  const last = options.value?.dates.last ? new Date(options.value.dates.last).getFullYear() : new Date().getFullYear()
  const out = []
  for (let y = last; y >= first; y--) out.push({ value: String(y), label: String(y) })
  return out
})
const year = computed(() => {
  const f = draft.value.from
  const to = draft.value.to
  return f && to && f.endsWith('-01-01') && to.endsWith('-12-31') && f.slice(0, 4) === to.slice(0, 4) ? f.slice(0, 4) : undefined
})
const showAdded = ref(!!(draft.value.added_from || draft.value.added_to))

// --- camera and library ----------------------------------------------------------------------------------
const makes = computed(() => [...new Set((options.value?.cameras ?? []).map((c) => c.make))].sort().map((m) => ({ value: m, label: m })))
const models = computed(() => (options.value?.cameras ?? []).filter((c) => c.model && (!draft.value.make || c.make === draft.value.make)).map((c) => ({ value: c.model, label: `${c.model} (${c.count})` })))
const lensItems = computed(() => (options.value?.lenses ?? []).map((l) => ({ value: l.lens, label: `${l.lens} (${l.count})` })))
const albumItems = computed(() => (options.value?.albums ?? []).map((a) => ({ value: a.id, label: a.title })))
const advanced = ref(!!(draft.value.make || draft.value.model || draft.value.lens || draft.value.album || draft.value.no_album || draft.value.archive || draft.value.favorite))
// Opening Advanced brings its filters into view inside the scrolling area (the action bar stays put).
const advancedEl = ref<HTMLElement>()
const scroller = ref<HTMLElement>()
watch(advanced, async (on) => {
  if (!on) return
  await nextTick()
  setTimeout(() => {
    const box = scroller.value?.getBoundingClientRect()
    const target = advancedEl.value?.getBoundingClientRect()
    if (!box || !target || target.bottom <= box.bottom) return
    // Only this area scrolls (scrollIntoView would also move the page behind the panel).
    const by = Math.min(target.bottom - box.bottom, target.top - box.top)
    const reduce = window.matchMedia('(prefers-reduced-motion: reduce)').matches
    scroller.value?.scrollBy({ top: by, behavior: reduce ? 'auto' : 'smooth' })
  }, 220) // after the collapsible's opening animation
})

const kinds = computed(() => [
  { value: 'all', label: t('lens.search.kindAll') },
  { value: 'photo', label: t('lens.search.photos') },
  { value: 'video', label: t('lens.search.videos') },
  ...(options.value?.media.live ? [{ value: 'live', label: t('lens.search.live') }] : []),
])
</script>

<template>
  <!-- A column that fits its container: the filters scroll on their own, the action bar never shrinks away.
       Container queries lay it out by its own width (the field's width on desktops, the screen on phones). -->
  <div class="@container flex min-h-0 min-w-0 flex-1 flex-col">
    <div ref="scroller" class="min-h-0 flex-1 space-y-5 overflow-y-auto overscroll-contain p-4 @lg:p-5">
      <!-- Search type -->
      <section :aria-labelledby="'sp-mode'">
        <h3 id="sp-mode" class="mb-2 text-xs font-semibold uppercase tracking-wide text-(--ui-text-muted)">{{ $t('lens.search.typeTitle') }}</h3>
        <div class="flex flex-wrap gap-1.5" role="radiogroup" :aria-label="$t('lens.search.typeTitle')">
          <button
            v-for="m in MODES"
            :key="m.value"
            type="button"
            role="radio"
            :aria-checked="mode === m.value"
            :disabled="!available(m.value)"
            class="flex items-center gap-1.5 rounded-full px-3 py-1.5 text-sm ring-1 transition-colors outline-none focus-visible:ring-2 focus-visible:ring-(--ui-primary) disabled:cursor-not-allowed disabled:opacity-45"
            :class="mode === m.value ? 'bg-(--ui-primary) text-(--ui-bg) ring-(--ui-primary)' : 'ring-(--ui-border) hover:bg-(--ui-bg-elevated)'"
            @click="set({ mode: m.value === 'context' ? undefined : m.value, sort: undefined })"
          >
            <UIcon :name="m.icon" class="size-4" />{{ $t(`lens.search.modes.${m.value}`) }}
          </button>
        </div>
        <p class="mt-2 text-xs text-(--ui-text-muted)">{{ $t(`lens.search.modeHints.${mode}`) }}</p>
      </section>

      <!-- People -->
      <section v-if="options?.people.some((p) => p.name)" :aria-labelledby="'sp-people'">
        <div class="mb-2 flex items-center gap-2">
          <h3 id="sp-people" class="me-auto text-xs font-semibold uppercase tracking-wide text-(--ui-text-muted)">{{ $t('lens.nav.people') }}</h3>
          <div v-if="chosenPeople.length > 1" class="inline-flex rounded-md bg-(--ui-bg-elevated) p-0.5 text-xs" role="radiogroup" :aria-label="$t('lens.search.peopleMatch')">
            <button v-for="m in (['any', 'all'] as const)" :key="m" type="button" role="radio" :aria-checked="(draft.people_match ?? 'any') === m" class="rounded px-2 py-1" :class="(draft.people_match ?? 'any') === m ? 'bg-(--ui-bg) font-medium shadow-sm' : 'text-(--ui-text-muted)'" @click="set({ people_match: m === 'any' ? undefined : m })">
              {{ $t(`lens.search.people_${m}`) }}
            </button>
          </div>
        </div>
        <UInput v-model="peopleQuery" size="sm" icon="i-lucide-search" class="mb-2 w-full @md:w-64" :placeholder="$t('lens.search.findPerson')" :aria-label="$t('lens.search.findPerson')" />
        <ul class="flex gap-3 overflow-x-auto pb-1">
          <li v-for="p in peopleList" :key="p.id" class="shrink-0">
            <button type="button" class="group flex w-16 flex-col items-center gap-1 outline-none" :aria-pressed="chosenPeople.includes(p.id)" @click="togglePerson(p.id)">
              <span class="relative block size-14 overflow-hidden rounded-full bg-(--ui-bg-elevated) ring-2 transition-[box-shadow] group-focus-visible:ring-(--ui-primary)" :class="chosenPeople.includes(p.id) ? 'ring-(--ui-primary)' : 'ring-transparent'">
                <img v-if="p.thumb" :src="p.thumb" alt="" loading="lazy" class="size-full object-cover">
                <span v-if="chosenPeople.includes(p.id)" class="absolute inset-0 grid place-items-center bg-(--ui-primary)/35"><UIcon name="i-lucide-check" class="size-6 text-white" /></span>
              </span>
              <span class="w-full truncate text-center text-xs">{{ p.name }}</span>
            </button>
          </li>
        </ul>
      </section>

      <!-- Dates -->
      <section :aria-labelledby="'sp-date'">
        <h3 id="sp-date" class="mb-2 text-xs font-semibold uppercase tracking-wide text-(--ui-text-muted)">{{ $t('lens.search.dateTitle') }}</h3>
        <div class="flex flex-wrap items-end gap-2">
          <UFormField :label="$t('lens.search.from')" size="sm"><UInput type="date" :model-value="draft.from ?? ''" @update:model-value="(v: string | number) => set({ from: String(v) || undefined })" /></UFormField>
          <UFormField :label="$t('lens.search.to')" size="sm"><UInput type="date" :model-value="draft.to ?? ''" @update:model-value="(v: string | number) => set({ to: String(v) || undefined })" /></UFormField>
          <UFormField :label="$t('lens.search.year')" size="sm">
            <USelect :model-value="year" :items="years" :placeholder="$t('lens.search.anyYear')" class="w-32" @update:model-value="(y: string) => set({ from: `${y}-01-01`, to: `${y}-12-31` })" />
          </UFormField>
          <UButton size="sm" color="neutral" variant="link" :icon="showAdded ? 'i-lucide-chevron-up' : 'i-lucide-chevron-down'" @click="showAdded = !showAdded">{{ $t('lens.search.addedDate') }}</UButton>
        </div>
        <div v-if="showAdded" class="mt-2 flex flex-wrap gap-2">
          <UFormField :label="$t('lens.search.addedFrom')" size="sm"><UInput type="date" :model-value="draft.added_from ?? ''" @update:model-value="(v: string | number) => set({ added_from: String(v) || undefined })" /></UFormField>
          <UFormField :label="$t('lens.search.addedTo')" size="sm"><UInput type="date" :model-value="draft.added_to ?? ''" @update:model-value="(v: string | number) => set({ added_to: String(v) || undefined })" /></UFormField>
        </div>
      </section>

      <!-- Places -->
      <section :aria-labelledby="'sp-place'">
        <h3 id="sp-place" class="mb-2 text-xs font-semibold uppercase tracking-wide text-(--ui-text-muted)">{{ $t('lens.nav.places') }}</h3>
        <div class="grid gap-2 @xl:grid-cols-3">
          <USelectMenu :model-value="draft.country" value-key="value" :items="countries" :search-input="{ placeholder: $t('lens.search.findCountry') }" :placeholder="$t('lens.search.country')" :aria-label="$t('lens.search.country')" class="w-full" @update:model-value="(v: string) => set({ country: v, region: undefined, city: undefined })" />
          <USelectMenu :model-value="draft.region" value-key="value" :items="regions" :disabled="!draft.country || !regions.length" :search-input="{ placeholder: $t('lens.search.findRegion') }" :placeholder="$t('lens.search.region')" :aria-label="$t('lens.search.region')" class="w-full" @update:model-value="(v: string) => set({ region: v, city: undefined })" />
          <USelectMenu :model-value="cityKey" value-key="value" :items="cities" :search-input="{ placeholder: $t('lens.search.findCity') }" :placeholder="$t('lens.search.city')" :aria-label="$t('lens.search.city')" class="w-full" @update:model-value="setCity" />
        </div>
        <div class="mt-2 flex flex-wrap gap-1.5" role="radiogroup" :aria-label="$t('lens.search.place')">
          <UButton v-for="v in (['any', 'with', 'without'] as const)" :key="v" size="xs" :color="(draft.location ?? 'any') === v ? 'primary' : 'neutral'" :variant="(draft.location ?? 'any') === v ? 'soft' : 'ghost'" role="radio" :aria-checked="(draft.location ?? 'any') === v" @click="set({ location: v === 'any' ? undefined : v })">
            {{ $t(v === 'any' ? 'lens.search.anyPlace' : v === 'with' ? 'lens.search.withPlace' : 'lens.search.withoutPlace') }}
          </UButton>
        </div>
      </section>

      <!-- Media -->
      <section :aria-labelledby="'sp-media'">
        <h3 id="sp-media" class="mb-2 text-xs font-semibold uppercase tracking-wide text-(--ui-text-muted)">{{ $t('lens.search.mediaTitle') }}</h3>
        <div class="flex flex-wrap gap-1.5" role="radiogroup" :aria-label="$t('lens.search.mediaTitle')">
          <UButton v-for="k in kinds" :key="k.value" size="sm" :color="(draft.kind ?? 'all') === k.value ? 'primary' : 'neutral'" :variant="(draft.kind ?? 'all') === k.value ? 'soft' : 'outline'" role="radio" :aria-checked="(draft.kind ?? 'all') === k.value" @click="set({ kind: k.value === 'all' ? undefined : k.value })">{{ k.label }}</UButton>
        </div>
      </section>

      <!-- Advanced -->
      <UCollapsible v-model:open="advanced">
        <UButton color="neutral" variant="ghost" size="sm" :trailing-icon="advanced ? 'i-lucide-chevron-up' : 'i-lucide-chevron-down'" class="-ms-2">{{ $t('lens.search.advanced') }}</UButton>
        <template #content>
          <div ref="advancedEl" class="mt-3 space-y-5">
            <section v-if="makes.length || lensItems.length" :aria-labelledby="'sp-camera'">
              <h3 id="sp-camera" class="mb-2 text-xs font-semibold uppercase tracking-wide text-(--ui-text-muted)">{{ $t('lens.search.camera') }}</h3>
              <div class="grid gap-2 @xl:grid-cols-3">
                <USelectMenu :model-value="draft.make" value-key="value" :items="makes" :placeholder="$t('lens.search.make')" :aria-label="$t('lens.search.make')" class="w-full" @update:model-value="(v: string) => set({ make: v, model: undefined })" />
                <USelectMenu :model-value="draft.model" value-key="value" :items="models" :disabled="!models.length" :placeholder="$t('lens.search.model')" :aria-label="$t('lens.search.model')" class="w-full" @update:model-value="(v: string) => set({ model: v })" />
                <USelectMenu :model-value="draft.lens" value-key="value" :items="lensItems" :disabled="!lensItems.length" :placeholder="$t('lens.search.lens')" :aria-label="$t('lens.search.lens')" class="w-full" @update:model-value="(v: string) => set({ lens: v })" />
              </div>
            </section>
            <section :aria-labelledby="'sp-library'">
              <h3 id="sp-library" class="mb-2 text-xs font-semibold uppercase tracking-wide text-(--ui-text-muted)">{{ $t('lens.search.library') }}</h3>
              <div class="flex flex-wrap items-center gap-x-5 gap-y-3">
                <UCheckbox :model-value="!!draft.favorite" :label="$t('lens.nav.favorites')" @update:model-value="(v: boolean | 'indeterminate') => set({ favorite: v === true ? '1' : undefined })" />
                <UCheckbox :model-value="!!draft.no_album" :label="$t('lens.search.notInAlbum')" @update:model-value="(v: boolean | 'indeterminate') => set({ no_album: v === true ? '1' : undefined, album: undefined })" />
                <USelect :model-value="draft.archive ?? 'exclude'" :items="[{ value: 'exclude', label: $t('lens.search.archiveExclude') }, { value: 'include', label: $t('lens.search.archiveInclude') }, { value: 'only', label: $t('lens.search.archiveOnly') }]" size="sm" class="w-48" :aria-label="$t('lens.nav.archive')" @update:model-value="(v: string) => set({ archive: v === 'exclude' ? undefined : v })" />
                <USelectMenu v-if="albumItems.length" :model-value="draft.album" value-key="value" :items="albumItems" :disabled="!!draft.no_album" :placeholder="$t('lens.search.album')" :aria-label="$t('lens.search.album')" size="sm" class="w-56" @update:model-value="(v: string) => set({ album: v })" />
              </div>
              <p class="mt-2 text-xs text-(--ui-text-muted)">{{ $t('lens.search.archiveHint') }}</p>
            </section>
          </div>
        </template>
      </UCollapsible>
      <p v-if="chosenPeople.length" class="sr-only" aria-live="polite">{{ chosenPeople.map(personName).join(', ') }}</p>
    </div>
    <footer class="flex shrink-0 items-center gap-2 border-t border-(--ui-border) bg-(--ui-bg) px-4 py-3 pb-[max(0.75rem,env(safe-area-inset-bottom))] @lg:px-5">
      <UButton color="neutral" variant="ghost" icon="i-lucide-x" class="shrink-0" @click="emit('clear')">{{ $t('lens.search.clearAll') }}</UButton>
      <span class="ms-auto hidden min-w-0 truncate text-xs text-(--ui-text-dimmed) @xl:inline">{{ $t('lens.search.keysHint') }}</span>
      <UButton icon="i-lucide-search" class="ms-auto shrink-0" @click="emit('submit')">{{ $t('lens.search.search') }}</UButton>
    </footer>
  </div>
</template>
