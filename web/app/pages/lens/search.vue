<script setup lang="ts">
import type { LensAsset, LensSearchFilters, LensSearchPage } from '~/utils/types'

// Search results (the search itself is in the header): the filters live in the address, so back and
// forward, refresh and links work; each filter is a chip that can be removed. Context results keep their
// order of relevance; the other searches are ordered by date (or as chosen). Full width, as in Immich.
definePageMeta({ layout: 'app' })
const { t, locale } = useI18n()
useHead({ title: () => `${t('lens.search.results')} · ${t('apps.lens.name')}` })
const searchSheet = useState('lens-search-sheet', () => false)
const route = useRoute()
const router = useRouter()
const lens = useLens()
const toast = useToast()
const errorText = useErrorText()
const countryName = useCountryName()
const { options, load: loadOptions } = useSearchOptions()

const filters = computed<LensSearchFilters>(() => readSearchQuery(route.query))
const context = computed(() => !!filters.value.q && (filters.value.mode ?? 'context') === 'context')
function set(patch: Partial<Record<keyof LensSearchFilters, string | undefined>>) {
  const query: Record<string, string> = { ...(filters.value as Record<string, string>) }
  for (const [k, v] of Object.entries(patch)) (v ? (query[k] = v) : delete query[k])
  router.push({ query })
}

const items = ref<LensAsset[] | null>(null)
const next = ref<string | null>(null)
const page = ref<Omit<LensSearchPage, 'items' | 'next'> | null>(null)
const failed = ref(false)
const more = ref(false)
const viewing = ref<LensAsset | null>(null)
const selected = ref(new Set<string>())
const anchor = ref<string | null>(null) // the last item selected: the start of a Shift range
const picking = ref<string[] | null>(null)
const locating = ref<string[] | null>(null)
let controller: AbortController | null = null

async function load() {
  controller?.abort() // a newer search replaces one still running
  controller = new AbortController()
  const signal = controller.signal
  items.value = null
  selected.value = new Set()
  anchor.value = null
  try {
    const result = await lens.search(filters.value, null, signal)
    const { items: found, next: cursor, ...rest } = result
    items.value = found
    next.value = cursor
    page.value = rest
    failed.value = false
  } catch {
    if (!signal.aborted) failed.value = true
  }
}
async function loadMore() {
  if (!next.value || more.value) return
  more.value = true
  const signal = controller?.signal
  try {
    const result = await lens.search(filters.value, next.value, signal)
    items.value = [...(items.value ?? []), ...result.items]
    next.value = result.next
  } catch (e) {
    if (!signal?.aborted) toast.add({ title: errorText(e), color: 'error' })
  } finally {
    more.value = false
  }
}
watch(filters, load, { deep: true, immediate: true })
watch(lens.revision, load)
onMounted(() => loadOptions())
onBeforeUnmount(() => controller?.abort())

// Shift + click selects from the anchor to the clicked item in result order (Immich's rule: from a
// selected item it clears instead); while Shift is held, the range is previewed.
const ranks = computed(() => new Map((items.value ?? []).map((a, i) => [a.id, i])))
const range = useRangePreview({ selected, anchor, rank: (id) => ranks.value.get(id), enabled: () => !viewing.value && !picking.value && !locating.value })
function toggle(a: LensAsset, shift = false) {
  const s = new Set(selected.value)
  const remove = s.has(a.id)
  const i = shift && anchor.value ? ranks.value.get(anchor.value) : undefined
  const j = ranks.value.get(a.id)
  if (i !== undefined && j !== undefined) {
    for (const x of items.value!.slice(Math.min(i, j), Math.max(i, j) + 1)) (remove ? s.delete(x.id) : s.add(x.id))
  } else if (remove) s.delete(a.id)
  else s.add(a.id)
  anchor.value = remove ? null : a.id
  selected.value = s
}
async function bulk(action: 'favorite' | 'archive' | 'trash') {
  try {
    const ids = [...selected.value]
    for (let i = 0; i < ids.length; i += 500) await lens.bulk(ids.slice(i, i + 500), action)
    if (action !== 'favorite') toast.add({ title: t(`lens.done.${action}`, { count: ids.length }), color: 'success' })
    lens.changed()
  } catch (e) {
    toast.add({ title: errorText(e), color: 'error' })
  }
}
const downloading = ref(false)
async function download() {
  downloading.value = true
  try {
    startDownload((await lens.archive({ ids: [...selected.value] })).url)
  } catch (e) {
    toast.add({ title: errorText(e), color: 'error' })
  } finally {
    downloading.value = false
  }
}

// --- filter chips -----------------------------------------------------------------------------------
const date = (d: string) => new Intl.DateTimeFormat(locale.value, { dateStyle: 'medium' }).format(new Date(`${d}T12:00:00`))
const chips = computed(() => {
  const fl = filters.value
  const out: { key: string; icon: string; label: string; remove: Partial<Record<keyof LensSearchFilters, undefined>> }[] = []
  if (fl.q) out.push({ key: 'q', icon: 'i-lucide-search', label: `${t(`lens.search.modes.${fl.mode ?? 'context'}`)}: ${fl.q}`, remove: { q: undefined, mode: undefined, sort: undefined } })
  if (fl.people) {
    const names = fl.people.split(',').map((id) => options.value?.people.find((p) => p.id === id)?.name || t('lens.people.unnamed'))
    out.push({ key: 'people', icon: 'i-lucide-users-round', label: names.join(fl.people_match === 'all' ? ' + ' : ` ${t('lens.search.or')} `), remove: { people: undefined, people_match: undefined } })
  }
  if (fl.city || fl.region || fl.country) {
    // The filter holds stored names; the chip shows them in the interface language when the options know them.
    const known = options.value?.places
    const city = (fl.city && known?.find((p) => p.name === fl.city && (!fl.region || p.region === fl.region))?.label) || fl.city
    const region = (fl.region && known?.find((p) => p.region === fl.region)?.region_label) || fl.region
    const parts = [city, fl.region && fl.region !== fl.city ? region : undefined, fl.country ? countryName(fl.country) : undefined].filter(Boolean)
    out.push({ key: 'place', icon: 'i-lucide-map-pin', label: parts.join(', '), remove: { city: undefined, region: undefined, country: undefined } })
  }
  if (fl.location) out.push({ key: 'location', icon: 'i-lucide-map-pin', label: t(fl.location === 'with' ? 'lens.search.withPlace' : 'lens.search.withoutPlace'), remove: { location: undefined } })
  if (fl.bbox) out.push({ key: 'bbox', icon: 'i-lucide-map', label: t('lens.search.mapArea'), remove: { bbox: undefined } })
  if (fl.from || fl.to) out.push({ key: 'date', icon: 'i-lucide-calendar', label: [fl.from ? date(fl.from) : '…', fl.to ? date(fl.to) : '…'].join(' – '), remove: { from: undefined, to: undefined } })
  if (fl.added_from || fl.added_to) out.push({ key: 'added', icon: 'i-lucide-calendar-plus', label: `${t('lens.search.addedDate')}: ${[fl.added_from ? date(fl.added_from) : '…', fl.added_to ? date(fl.added_to) : '…'].join(' – ')}`, remove: { added_from: undefined, added_to: undefined } })
  if (fl.kind) out.push({ key: 'kind', icon: fl.kind === 'video' ? 'i-lucide-film' : 'i-lucide-image', label: t(fl.kind === 'video' ? 'lens.search.videos' : fl.kind === 'live' ? 'lens.search.live' : 'lens.search.photos'), remove: { kind: undefined } })
  if (fl.make || fl.model) out.push({ key: 'camera', icon: 'i-lucide-camera', label: [fl.make, fl.model].filter(Boolean).join(' '), remove: { make: undefined, model: undefined } })
  if (fl.lens) out.push({ key: 'lens', icon: 'i-lucide-aperture', label: fl.lens, remove: { lens: undefined } })
  if (fl.favorite) out.push({ key: 'favorite', icon: 'i-lucide-heart', label: t('lens.nav.favorites'), remove: { favorite: undefined } })
  if (fl.archive) out.push({ key: 'archive', icon: 'i-lucide-archive', label: t(fl.archive === 'only' ? 'lens.search.archiveOnly' : 'lens.search.archiveInclude'), remove: { archive: undefined } })
  if (fl.album) out.push({ key: 'album', icon: 'i-lucide-book-image', label: options.value?.albums.find((a) => a.id === fl.album)?.title || t('lens.search.album'), remove: { album: undefined } })
  if (fl.no_album) out.push({ key: 'no_album', icon: 'i-lucide-book-x', label: t('lens.search.notInAlbum'), remove: { no_album: undefined } })
  return out
})
const sorts = computed(() => [
  ...(context.value ? [{ value: 'relevance', label: t('lens.search.sortRelevance') }] : []),
  { value: 'newest', label: t('lens.search.sortNewest') },
  { value: 'oldest', label: t('lens.search.sortOldest') },
  { value: 'added', label: t('lens.search.sortAdded') },
])
function back() {
  if (window.history.state?.back) router.back()
  else navigateTo('/lens/explore')
}
const summary = computed(() => {
  if (!items.value) return ''
  if (page.value?.mode === 'smart') return t('lens.search.bestMatches', { count: items.value.length })
  return t('lens.search.resultCount', { count: page.value?.total ?? items.value.length })
})
function label(a: LensAsset) {
  const when = new Intl.DateTimeFormat(locale.value, { dateStyle: 'medium', timeStyle: 'short' }).format(new Date(a.taken_at.includes('T') ? a.taken_at : a.taken_at.replace(' ', 'T')))
  return `${a.kind === 'video' ? t('lens.video') : t('lens.photo')}, ${when}`
}
</script>

<template>
  <LensGate>
    <LensFrame focus :selecting="selected.size > 0">
      <template #selection>
        <div class="flex min-w-0 flex-1 items-center gap-1 sm:gap-2" role="toolbar">
          <UButton icon="i-lucide-x" color="neutral" variant="ghost" size="lg" :aria-label="$t('lens.clearSelection')" @click="selected = new Set()" />
          <p class="me-auto truncate font-title text-xl font-semibold tracking-[-0.02em] text-(--ui-text-highlighted)" aria-live="polite">{{ $t('lens.selectedTitle', selected.size) }}</p>
          <UButton color="neutral" variant="ghost" square :aria-label="$t('lens.actions.favorite')" @click="bulk('favorite')"><LensHeart :filled="false" class="size-5" /></UButton>
          <UButton icon="i-lucide-book-plus" color="neutral" variant="ghost" :aria-label="$t('lens.actions.addToAlbum')" @click="picking = [...selected]" />
          <UButton icon="i-lucide-map-pin-pen" color="neutral" variant="ghost" :aria-label="$t('lens.location.setForSelection')" @click="locating = [...selected]" />
          <UButton icon="i-lucide-download" color="neutral" variant="ghost" :loading="downloading" :aria-label="$t('lens.actions.download')" @click="download" />
          <UButton icon="i-lucide-archive" color="neutral" variant="ghost" :aria-label="$t('lens.actions.archive')" @click="bulk('archive')" />
          <UButton icon="i-lucide-trash-2" color="neutral" variant="ghost" :aria-label="$t('lens.actions.trash')" @click="bulk('trash')" />
        </div>
      </template>
      <template #toolbar>
        <UButton icon="i-lucide-arrow-left" color="neutral" variant="ghost" class="rtl:rotate-180" :aria-label="$t('common.back')" @click="back" />
        <div class="me-auto min-w-0">
          <h1 class="truncate">{{ $t('lens.search.results') }}</h1>
          <p class="truncate text-xs text-(--ui-text-muted)" aria-live="polite">{{ summary }}</p>
        </div>
        <USelect v-if="!context || filters.sort" :model-value="filters.sort ?? (context ? 'relevance' : 'newest')" :items="sorts" size="sm" class="w-44" :aria-label="$t('lens.search.sort')" @update:model-value="(v: string) => set({ sort: v === (context ? 'relevance' : 'newest') ? undefined : v })" />
        <LensDensityControl v-if="items?.length" />
      </template>

      <!-- Phones (design 05-web-mobile): the search field is in the page; it opens the search sheet. -->
      <button type="button" class="mb-4 flex h-12 w-full items-center gap-3 rounded-[14px] border border-(--ui-border) bg-(--ui-bg) px-4 text-start text-[15px] text-(--ui-text-dimmed) sm:hidden" @click="searchSheet = true">
        <UIcon name="i-lucide-search" class="size-5 shrink-0 text-(--cloudy-icon)" />
        <span class="truncate" :class="filters.q ? 'text-(--ui-text-highlighted)' : ''">{{ filters.q || $t('lens.search.placeholders.context') }}</span>
      </button>
      <div v-if="chips.length" class="mb-4 flex flex-wrap items-center gap-1.5" :aria-label="$t('lens.search.activeFilters')" role="group">
        <span v-for="c in chips" :key="c.key" class="inline-flex max-w-full items-center gap-1.5 rounded-full bg-(--ui-bg-elevated) py-1 ps-3 pe-1 text-sm">
          <UIcon :name="c.icon" class="size-3.5 shrink-0 text-(--ui-text-muted)" />
          <span class="truncate">{{ c.label }}</span>
          <button type="button" class="grid size-6 place-items-center rounded-full text-(--ui-text-muted) outline-none hover:bg-(--ui-bg-accented) hover:text-(--ui-text) focus-visible:ring-2 focus-visible:ring-(--ui-primary)" :aria-label="$t('lens.search.removeFilterNamed', { name: c.label })" @click="set(c.remove)">
            <UIcon name="i-lucide-x" class="size-3.5" />
          </button>
        </span>
        <UButton size="sm" color="neutral" variant="link" @click="router.push({ query: {} })">{{ $t('lens.search.clearAll') }}</UButton>
      </div>

      <UAlert v-if="page?.smart" class="mb-4" color="warning" variant="subtle" icon="i-lucide-info" :title="$t(`lens.search.smartOff.${page.smart}`)">
        <template #actions>
          <UButton size="xs" color="neutral" variant="outline" @click="set({ mode: 'filename' })">{{ $t('lens.search.tryFilename') }}</UButton>
        </template>
      </UAlert>
      <p v-if="page?.pending && (page.mode === 'smart' || page.mode === 'ocr')" class="mb-3 text-xs text-(--ui-text-muted)">
        {{ $t(page.mode === 'ocr' ? 'lens.search.ocrPending' : 'lens.search.stillLearning', { count: page.pending }) }}
      </p>
      <div v-if="page?.suggestions && (page.suggestions.people.length || page.suggestions.places.length)" class="mb-4 flex flex-wrap gap-1.5">
        <UButton v-for="p in page.suggestions.people" :key="p.id" size="xs" color="neutral" variant="soft" icon="i-lucide-user-round" @click="set({ q: undefined, mode: undefined, people: p.id })">{{ $t('lens.search.photosOf', { name: p.label }) }}</UButton>
        <UButton v-for="p in page.suggestions.places" :key="`${p.name}:${p.country}`" size="xs" color="neutral" variant="soft" icon="i-lucide-map-pin" @click="set({ q: undefined, mode: undefined, city: p.original_name ?? p.name, region: (p.original_region ?? p.region) || undefined, country: p.country ?? undefined })">{{ [p.name, p.country ? countryName(p.country) : ''].filter(Boolean).join(', ') }}</UButton>
      </div>

      <div v-if="failed" class="py-24 text-center">
        <p class="text-sm text-(--ui-text-muted)">{{ $t('common.unavailable') }}</p>
        <UButton class="mt-4" color="neutral" variant="outline" icon="i-lucide-rotate-ccw" @click="load">{{ $t('common.retry') }}</UButton>
      </div>
      <div v-else-if="!items" class="grid grid-cols-[repeat(auto-fill,minmax(10rem,1fr))] gap-0.5" role="status">
        <div v-for="n in 12" :key="n" class="aspect-[4/3] animate-pulse bg-(--ui-bg-elevated)" />
        <span class="sr-only">{{ $t('common.loading') }}</span>
      </div>
      <div v-else-if="!items.length && !page?.smart" class="grid place-items-center py-24 text-center">
        <span class="grid size-14 place-items-center rounded-2xl bg-(--ui-bg-elevated)"><UIcon name="i-lucide-search-x" class="size-6 text-(--ui-text-muted)" /></span>
        <p class="mt-3 font-medium text-(--ui-text-highlighted)">{{ $t('lens.search.none') }}</p>
        <p class="mt-1 max-w-sm text-sm text-(--ui-text-muted)">{{ $t('lens.search.noneHint') }}</p>
      </div>
      <template v-else-if="items.length">
        <LensJustifiedGrid :items="items" :selected="selected" :label="$t('lens.search.results')" :item-label="label" @open="(a: LensAsset) => (viewing = a)" :range="range" @toggle="(a: LensAsset, shift: boolean) => toggle(a, shift)" @near-end="loadMore" />
        <div v-if="more" class="flex justify-center py-6" role="status"><UIcon name="i-lucide-loader-circle" class="size-5 animate-spin text-(--ui-text-muted)" /></div>
      </template>

      <LensViewer
        v-if="viewing"
        :asset="viewing"
        :list="items ?? []"
        view="timeline"
        :album-id="null"
        :highlight-text="filters.mode === 'ocr' ? filters.q : undefined"
        @close="viewing = null"
        @navigate="(a: LensAsset) => (viewing = a)"
        @changed="lens.changed()"
        @add-to-album="(ids: string[]) => (picking = ids)"
        @near-end="loadMore"
      />
      <LensAlbumPicker v-if="picking" :ids="picking" @close="picking = null" @done="picking = null; selected = new Set()" />
      <LensLocationDialog v-if="locating" :ids="locating" @close="locating = null" @saved="locating = null; selected = new Set(); load()" />
    </LensFrame>
  </LensGate>
</template>
