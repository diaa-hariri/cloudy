<script setup lang="ts">
import type { LensFacesStatus, LensPeopleSuggestion, LensPerson } from '~/utils/types'

// People recognised in the library. Names come only from the user. Cards can be named in place,
// favourited, hidden and merged; likely duplicates are suggested; recognition progress is shown while
// the library is still being scanned.
definePageMeta({ layout: 'app' })
const { t } = useI18n()
useHead({ title: () => `${t('lens.nav.people')} · ${t('apps.lens.name')}` })
const lens = useLens()
const NuxtLinkComponent = resolveComponent('NuxtLink')
const toast = useToast()
const errorText = useErrorText()
const offerUndo = useFaceUndo()

const people = ref<LensPerson[] | null>(null)
const unassigned = ref(0)
const status = ref<LensFacesStatus | null>(null)
const suggestions = ref<LensPeopleSuggestion[]>([])
const failed = ref(false)
const showHidden = ref(false)
// Order and filter, kept in this browser (as Immich's people page offers them).
const sort = useCookie<'photos' | 'name' | 'updated'>('cloudy_lens_people_sort', { default: () => 'photos', sameSite: 'strict', maxAge: 60 * 60 * 24 * 365 })
const show = ref<'all' | 'named' | 'unnamed' | 'favorites'>('all')
const q = ref('')
async function load() {
  try {
    const answer = await lens.people()
    people.value = answer.people
    unassigned.value = answer.unassigned_faces
    status.value = answer.status
    failed.value = false
    suggestions.value = (await lens.suggestions().catch(() => ({ suggestions: [] }))).suggestions
  } catch {
    failed.value = true
  }
}
onMounted(load)
watch(lens.revision, load)
// While the library is being scanned, the page follows along.
let timer: ReturnType<typeof setInterval> | undefined
onMounted(() => {
  timer = setInterval(() => {
    if (document.visibilityState === 'visible' && status.value?.pending) load()
  }, 15_000)
})
onBeforeUnmount(() => clearInterval(timer))

const visible = computed(() => {
  const term = q.value.trim().toLocaleLowerCase()
  const list = (people.value ?? []).filter(
    (p) =>
      (showHidden.value || !p.hidden) &&
      (!term || p.name.toLocaleLowerCase().includes(term)) &&
      (show.value === 'all' || (show.value === 'named' ? !!p.name : show.value === 'unnamed' ? !p.name : p.favorite)),
  )
  if (sort.value === 'name') return [...list].sort((a, b) => (a.name || '\uffff').localeCompare(b.name || '\uffff'))
  if (sort.value === 'updated') return [...list].sort((a, b) => String(b.updated_at).localeCompare(String(a.updated_at)))
  return list // the server's order: favourites, named, most photos
})
const named = computed(() => visible.value.filter((p) => p.name))
const unnamed = computed(() => visible.value.filter((p) => !p.name))
const namedTotal = computed(() => (people.value ?? []).filter((p) => p.name && !p.hidden).length)
const hiddenCount = computed(() => (people.value ?? []).filter((p) => p.hidden).length)
const progress = computed(() => {
  const s = status.value
  if (!s || !s.pending) return null
  const total = s.done + s.pending + s.failed
  return { done: s.done, total, percent: total ? Math.round((s.done / total) * 100) : 0 }
})

// --- naming in place ---
const editing = ref<string | null>(null)
const draft = ref('')
function startEdit(p: LensPerson) {
  editing.value = p.id
  draft.value = p.name
  nextTick(() => document.getElementById(`name-${p.id}`)?.focus())
}
async function saveName(p: LensPerson) {
  if (editing.value !== p.id) return
  editing.value = null
  const name = draft.value.trim()
  if (name === p.name) return
  try {
    Object.assign(p, await lens.updatePerson(p.id, { name: name || null }))
  } catch (e) {
    toast.add({ title: errorText(e), color: 'error' })
  }
}
async function patch(p: LensPerson, body: { hidden?: boolean; favorite?: boolean }) {
  try {
    Object.assign(p, await lens.updatePerson(p.id, body))
    if (body.hidden !== undefined) toast.add({ title: body.hidden ? t('lens.people.hiddenDone') : t('lens.people.shownDone'), color: 'success' })
  } catch (e) {
    toast.add({ title: errorText(e), color: 'error' })
  }
}

// --- merging ---
const selecting = ref(false)
const selected = ref(new Set<string>())
function toggle(p: LensPerson) {
  const next = new Set(selected.value)
  if (next.has(p.id)) next.delete(p.id)
  else next.add(p.id)
  selected.value = next
}
const mergeTarget = computed(() => {
  // Keep the named person with the most photos; their name and picture stay.
  const chosen = (people.value ?? []).filter((p) => selected.value.has(p.id))
  return [...chosen].sort((a, b) => Number(!a.name) - Number(!b.name) || b.assets - a.assets)[0] ?? null
})
const confirmMerge = ref(false)
async function merge() {
  const target = mergeTarget.value
  if (!target) return
  try {
    const answer = await lens.mergePeople(target.id, [...selected.value].filter((id) => id !== target.id))
    const title = t('lens.people.merged', { count: selected.value.size })
    if (answer.undo) offerUndo(title, answer.undo, load)
    else toast.add({ title, color: 'success' })
    selected.value = new Set()
    selecting.value = false
    confirmMerge.value = false
    load()
  } catch (e) {
    toast.add({ title: errorText(e), color: 'error' })
  }
}
async function acceptSuggestion(s: LensPeopleSuggestion) {
  const [keep, drop] = !s.a.name && s.b.name ? [s.b, s.a] : s.a.assets >= s.b.assets || s.a.name ? [s.a, s.b] : [s.b, s.a]
  try {
    const answer = await lens.mergePeople(keep.id, [drop.id])
    if (answer.undo) offerUndo(t('lens.people.merged', { count: 2 }), answer.undo, load)
    else toast.add({ title: t('lens.people.merged', { count: 2 }), color: 'success' })
    load()
  } catch (e) {
    toast.add({ title: errorText(e), color: 'error' })
  }
}
async function rejectSuggestion(s: LensPeopleSuggestion) {
  suggestions.value = suggestions.value.filter((x) => x !== s)
  await lens.notSame(s.a.id, s.b.id).catch(() => undefined)
}
const showSuggestions = ref(false)
</script>

<template>
  <LensGate>
    <LensFrame :selecting="selecting">
      <template #selection>
        <div class="flex min-w-0 flex-1 items-center gap-1 sm:gap-2" role="toolbar">
          <UButton icon="i-lucide-x" color="neutral" variant="ghost" size="lg" :aria-label="$t('common.cancel')" @click="selecting = false; selected = new Set()" />
          <p class="me-auto truncate font-title text-xl font-semibold tracking-[-0.02em] text-(--ui-text-highlighted)" aria-live="polite">{{ $t('lens.people.selected', { count: selected.size }) }}</p>
          <UButton icon="i-lucide-merge" :disabled="selected.size < 2" @click="confirmMerge = true">{{ $t('lens.people.merge') }}</UButton>
        </div>
      </template>
      <template #toolbar>
        <div class="me-auto min-w-0">
          <h1>{{ $t('lens.nav.people') }}</h1>
          <p v-if="people">{{ $t('lens.people.meta', { people: $t('lens.people.total', people.length - hiddenCount), named: $t('lens.people.namedCount', namedTotal) }) }}</p>
        </div>
        <USelect v-model="show" size="sm" class="hidden w-36 md:flex" :aria-label="$t('lens.people.show')" :items="[{ value: 'all', label: $t('lens.people.showAll') }, { value: 'named', label: $t('lens.people.showNamed') }, { value: 'unnamed', label: $t('lens.people.showUnnamed') }, { value: 'favorites', label: $t('lens.people.showFavorites') }]" />
        <USelect v-model="sort" size="sm" class="hidden w-40 md:flex" :aria-label="$t('lens.people.sort')" :items="[{ value: 'photos', label: $t('lens.people.sortPhotos') }, { value: 'name', label: $t('lens.people.sortName') }, { value: 'updated', label: $t('lens.people.sortUpdated') }]" />
        <UButton v-if="(people?.length ?? 0) > 1" icon="i-lucide-merge" color="neutral" variant="ghost" @click="selecting = true"><span class="hidden md:inline">{{ $t('lens.people.merge') }}</span></UButton>
        <UButton v-if="hiddenCount" :icon="showHidden ? 'i-lucide-eye-off' : 'i-lucide-eye'" color="neutral" variant="ghost" :aria-pressed="showHidden" @click="showHidden = !showHidden">
          <span class="hidden md:inline">{{ showHidden ? $t('lens.people.hideHidden') : $t('lens.people.showHidden', { count: hiddenCount }) }}</span>
        </UButton>
      </template>

      <div v-if="failed" class="py-24 text-center">
        <p class="text-sm text-(--ui-text-muted)">{{ $t('common.unavailable') }}</p>
        <UButton class="mt-4" color="neutral" variant="outline" icon="i-lucide-rotate-ccw" @click="load">{{ $t('common.retry') }}</UButton>
      </div>
      <div v-else-if="!people" class="flex justify-center py-24" role="status"><UIcon name="i-lucide-loader-circle" class="size-6 animate-spin text-(--ui-text-muted)" /><span class="sr-only">{{ $t('common.loading') }}</span></div>
      <template v-else>
        <!-- Unrecognised faces, search, progress and suggestions (design 20) -->
        <div class="mb-8 grid gap-3 md:grid-cols-2 xl:grid-cols-[repeat(auto-fill,minmax(20rem,1fr))]">
          <div v-if="progress" class="flex items-center gap-3 rounded-xl bg-(--ui-bg-elevated)/60 p-3 ring-1 ring-(--ui-border)" role="status">
            <span class="grid size-10 shrink-0 place-items-center rounded-full bg-(--ui-primary)/10 text-(--ui-primary)"><UIcon name="i-lucide-scan-face" class="size-5" /></span>
            <div class="min-w-0 flex-1">
              <p class="text-sm font-medium text-(--ui-text-highlighted)">{{ status?.paused ? $t('lens.people.paused') : $t('lens.people.scanning') }}</p>
              <UProgress :model-value="progress.percent" size="xs" class="mt-1.5" />
              <p class="mt-1 text-xs tabular-nums text-(--ui-text-muted)">{{ $t('lens.people.scanned', { done: progress.done, total: progress.total }) }}</p>
            </div>
          </div>
          <button v-if="suggestions.length" type="button" class="flex items-center gap-3 rounded-xl bg-(--ui-bg-elevated)/60 p-3 text-start ring-1 ring-(--ui-border) hover:bg-(--ui-bg-elevated)" @click="showSuggestions = true">
            <span class="flex shrink-0 -space-x-3 rtl:space-x-reverse">
              <span v-for="p in [suggestions[0]!.a, suggestions[0]!.b]" :key="p.id" class="size-10 overflow-hidden rounded-full ring-2 ring-(--ui-bg)"><img v-if="p.thumb" :src="p.thumb" alt="" class="size-full object-cover"></span>
            </span>
            <span class="min-w-0 flex-1">
              <span class="block text-sm font-medium text-(--ui-text-highlighted)">{{ $t('lens.people.suggestionsTitle', { count: suggestions.length }) }}</span>
              <span class="block text-xs text-(--ui-text-muted)">{{ $t('lens.people.suggestionsHint') }}</span>
            </span>
            <UIcon name="i-lucide-chevron-right" class="size-4 text-(--ui-text-muted) rtl:rotate-180" />
          </button>
          <NuxtLink v-if="unassigned" to="/lens/people/unassigned" class="order-first flex min-h-[68px] items-center gap-3 rounded-2xl bg-(--ui-bg) p-3.5 shadow-[0_6px_18px_var(--cloudy-shadow)] ring-1 ring-(--ui-border) transition-colors hover:bg-(--ui-bg-elevated)">
            <span class="grid size-10 shrink-0 place-items-center rounded-full bg-(--ui-bg-accented)"><UIcon name="i-lucide-user-round-search" class="size-5 text-(--ui-text-muted)" /></span>
            <span class="min-w-0 flex-1">
              <span class="block text-sm font-medium text-(--ui-text-highlighted)">{{ $t('lens.people.unassignedTitle', { count: unassigned }) }}</span>
              <span class="block text-xs text-(--ui-text-muted)">{{ $t('lens.people.unassignedCta') }}</span>
            </span>
            <UIcon name="i-lucide-chevron-right" class="size-4 text-(--ui-text-muted) rtl:rotate-180" />
          </NuxtLink>
          <label class="order-first flex min-h-[68px] items-center gap-3 rounded-2xl bg-(--ui-bg) px-4 shadow-[0_6px_18px_var(--cloudy-shadow)] ring-1 ring-(--ui-border) focus-within:ring-2 focus-within:ring-(--ui-primary)">
            <UIcon name="i-lucide-search" class="size-[18px] shrink-0 text-(--cloudy-icon)" />
            <input v-model="q" type="search" class="min-w-0 flex-1 bg-transparent text-[15px] text-(--ui-text-highlighted) outline-none placeholder:text-(--ui-text-dimmed)" :placeholder="$t('lens.people.search')" :aria-label="$t('lens.people.search')">
          </label>
        </div>

        <div v-if="!people.length" class="grid place-items-center py-20 text-center">
          <span class="grid size-16 place-items-center rounded-2xl bg-(--ui-bg-elevated)"><UIcon name="i-lucide-users-round" class="size-7 text-(--ui-text-muted)" /></span>
          <p class="mt-4 font-medium text-(--ui-text-highlighted)">{{ status && !status.enabled ? $t('lens.people.disabledTitle') : $t('lens.people.emptyTitle') }}</p>
          <p class="mt-1 max-w-sm text-sm text-(--ui-text-muted)">{{ status && !status.enabled ? $t('lens.people.disabledHint') : $t('lens.people.emptyHint') }}</p>
        </div>

        <section v-for="group in [{ key: 'named', list: named }, { key: 'unnamed', list: unnamed }]" v-show="group.list.length" :key="group.key" class="mb-8" :aria-label="group.key === 'named' ? $t('lens.people.named') : $t('lens.people.unnamedGroup')">
          <h2 class="mb-4 font-title text-[19px] font-semibold tracking-[-0.02em] text-(--ui-text-highlighted)">{{ group.key === 'named' ? $t('lens.people.named') : $t('lens.people.unnamedGroup') }} <span class="ms-1 font-sans text-sm font-normal text-(--ui-text-dimmed)">{{ group.list.length }}</span></h2>
          <ul class="grid grid-cols-[repeat(auto-fill,minmax(8.5rem,1fr))] gap-x-4 gap-y-7 sm:grid-cols-[repeat(auto-fill,minmax(9.5rem,1fr))]">
            <li v-for="p in group.list" :key="p.id" class="group relative text-center" :class="p.hidden ? 'opacity-55' : ''">
              <component
                :is="selecting ? 'button' : NuxtLinkComponent"
                :to="selecting ? undefined : `/lens/people/${p.id}`"
                :type="selecting ? 'button' : undefined"
                class="relative mx-auto block aspect-square w-full max-w-30 overflow-hidden rounded-full bg-(--ui-bg-elevated) shadow-[0_10px_24px_var(--cloudy-shadow)] outline-none ring-offset-2 ring-offset-(--ui-bg) transition-[transform,box-shadow] duration-200 hover:scale-[1.03] focus-visible:ring-2 focus-visible:ring-(--ui-primary)"
                :class="selected.has(p.id) ? 'scale-95 ring-3 ring-(--ui-primary)' : ''"
                :aria-label="p.name || $t('lens.people.unnamed')"
                :aria-pressed="selecting ? selected.has(p.id) : undefined"
                @click="selecting && toggle(p)"
              >
                <img v-if="p.thumb" :src="p.thumb" alt="" loading="lazy" class="size-full object-cover">
                <UIcon v-else name="i-lucide-user-round" class="absolute inset-0 m-auto size-10 text-(--ui-text-dimmed)" />
                <UIcon v-if="selected.has(p.id)" name="i-lucide-circle-check" class="absolute end-2 top-2 size-6 rounded-full bg-white text-(--ui-primary)" />
              </component>
              <UIcon v-if="p.favorite" name="i-lucide-star" class="absolute start-[12%] top-1 size-4 fill-amber-400 text-amber-400 drop-shadow" />
              <div class="mt-2.5 px-1">
                <input
                  v-if="editing === p.id"
                  :id="`name-${p.id}`"
                  v-model="draft"
                  class="w-full rounded-md bg-(--ui-bg-elevated) px-2 py-1 text-center text-sm font-medium text-(--ui-text-highlighted) outline-none ring-2 ring-(--ui-primary)"
                  :aria-label="$t('lens.people.name')"
                  maxlength="120"
                  @keydown.enter="saveName(p)"
                  @keydown.esc="editing = null"
                  @blur="saveName(p)"
                >
                <button v-else type="button" class="w-full truncate rounded-md px-2 py-0.5 text-[15px] font-semibold hover:bg-(--ui-bg-elevated)" :class="p.name ? 'text-(--ui-text-highlighted)' : 'text-(--ui-text-muted)'" @click="startEdit(p)">
                  {{ p.name || $t('lens.people.addName') }}
                </button>
                <p class="text-[13px] tabular-nums text-(--ui-text-dimmed)">{{ $t('lens.people.photos', p.assets) }}</p>
              </div>
              <UDropdownMenu
                v-if="!selecting"
                :items="[[
                  { label: p.favorite ? $t('lens.people.unfavorite') : $t('lens.people.favorite'), icon: 'i-lucide-star', onSelect: () => patch(p, { favorite: !p.favorite }) },
                  { label: $t('lens.people.rename'), icon: 'i-lucide-pencil', onSelect: () => startEdit(p) },
                  { label: p.hidden ? $t('lens.people.unhide') : $t('lens.people.hide'), icon: p.hidden ? 'i-lucide-eye' : 'i-lucide-eye-off', onSelect: () => patch(p, { hidden: !p.hidden }) },
                ]]"
                :content="{ align: 'end' }"
              >
                <UButton icon="i-lucide-ellipsis" size="xs" color="neutral" variant="solid" class="absolute end-[8%] top-1 opacity-0 shadow transition-opacity group-hover:opacity-100 focus-visible:opacity-100" :aria-label="$t('lens.people.actions', { name: p.name || $t('lens.people.unnamed') })" />
              </UDropdownMenu>
            </li>
          </ul>
        </section>
      </template>

      <UModal v-model:open="confirmMerge" :title="$t('lens.people.mergeTitle', { count: selected.size })" :description="$t('lens.people.mergeBody', { name: mergeTarget?.name || $t('lens.people.unnamed') })">
        <template #footer>
          <div class="flex w-full justify-end gap-2">
            <UButton color="neutral" variant="ghost" @click="confirmMerge = false">{{ $t('common.cancel') }}</UButton>
            <UButton icon="i-lucide-merge" @click="merge">{{ $t('lens.people.merge') }}</UButton>
          </div>
        </template>
      </UModal>

      <USlideover v-model:open="showSuggestions" :title="$t('lens.people.suggestionsTitle', { count: suggestions.length })" :description="$t('lens.people.suggestionsHint')">
        <template #body>
          <ul class="space-y-3">
            <li v-for="s in suggestions" :key="`${s.a.id}:${s.b.id}`" class="rounded-xl p-3 ring-1 ring-(--ui-border)">
              <div class="flex items-center justify-center gap-4">
                <NuxtLink v-for="p in [s.a, s.b]" :key="p.id" :to="`/lens/people/${p.id}`" class="w-28 text-center">
                  <span class="mx-auto block size-20 overflow-hidden rounded-full bg-(--ui-bg-elevated)"><img v-if="p.thumb" :src="p.thumb" alt="" class="size-full object-cover"></span>
                  <span class="mt-1.5 block truncate text-sm font-medium">{{ p.name || $t('lens.people.unnamed') }}</span>
                  <span class="block text-xs text-(--ui-text-muted)">{{ $t('lens.count', { count: p.assets }) }}</span>
                </NuxtLink>
              </div>
              <p class="mt-3 text-center text-sm text-(--ui-text-highlighted)">{{ $t('lens.people.samePerson') }}</p>
              <div class="mt-2 flex justify-center gap-2">
                <UButton size="sm" icon="i-lucide-check" @click="acceptSuggestion(s)">{{ $t('lens.people.yesMerge') }}</UButton>
                <UButton size="sm" color="neutral" variant="outline" icon="i-lucide-x" @click="rejectSuggestion(s)">{{ $t('lens.people.notSame') }}</UButton>
              </div>
            </li>
          </ul>
        </template>
      </USlideover>
    </LensFrame>
  </LensGate>
</template>
