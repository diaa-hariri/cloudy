<script setup lang="ts">
import type { LensAsset, LensDupDetail, LensDupGroupSummary, LensDupLevel, LensDupOverview, LensDupPreview } from '~/utils/types'

// Duplicate review: one group at a time, its copies side by side with their metadata, a recommended copy
// and why, Keep or Trash per copy, a full-screen comparison with synchronised zoom, stacking, "review
// later", "not duplicates", bulk review of selected groups, undo, and progress that lives on the server.
// Nothing is deleted here: trashed copies wait 30 days in the Cloudy trash.
definePageMeta({ layout: 'app' })
const { t } = useI18n()
const lens = useLens()
const f = useFormat()
const toast = useToast()
const errorText = useErrorText()
const route = useRoute()
const router = useRouter()
const { fields, differing } = useDupFields()

const level = computed<LensDupLevel>(() => (route.query.level === 'similar' ? 'similar' : 'duplicate'))
useHead({ title: () => `${t(level.value === 'similar' ? 'lens.utilities.similar' : 'lens.utilities.duplicates')} · ${t('apps.lens.name')}` })

const overview = ref<LensDupOverview | null>(null)
const failed = ref(false)
const filter = ref<'all' | 'open' | 'skipped'>('all')
const groups = computed(() => (overview.value?.groups ?? []).filter((g) => filter.value === 'all' || g.state === filter.value))
async function loadOverview() {
  try {
    overview.value = await lens.duplicates(level.value)
    failed.value = false
    const present = new Set(overview.value.groups.map((g) => g.id))
    selected.value = new Set([...selected.value].filter((id) => present.has(id)))
  } catch {
    failed.value = true
  }
}

const currentId = computed(() => {
  const q = route.query.group
  return typeof q === 'string' && groups.value.some((g) => g.id === q) ? q : (groups.value[0]?.id ?? null)
})
const position = computed(() => groups.value.findIndex((g) => g.id === currentId.value))
function go(index: number) {
  const g = groups.value[Math.max(0, Math.min(groups.value.length - 1, index))]
  if (g) router.replace({ query: { ...route.query, group: g.id } })
}

// --- the current group --------------------------------------------------------------------------------
const cache = new Map<string, LensDupDetail>()
const detail = ref<LensDupDetail | null>(null)
const detailFailed = ref(false)
const keep = reactive<Record<string, boolean>>({})
// What resolving would do (server preview), the location chosen when copies disagree, and whether the
// kept copy is completed from the others.
const preview = ref<LensDupPreview | null>(null)
const locationFrom = ref<string>('') // '' = leave the kept copy without a location
const merge = ref(true)
const SHOWN = 24
const more = ref(false)
async function fetchDetail(id: string) {
  const hit = cache.get(id)
  if (hit) return hit
  const d = await lens.duplicate(id)
  cache.set(id, d)
  return d
}
watch(
  currentId,
  async (id) => {
    detail.value = null
    detailFailed.value = false
    preview.value = null
    locationFrom.value = ''
    more.value = false
    if (!id) return
    try {
      const d = await fetchDetail(id)
      if (id !== currentId.value) return
      for (const k of Object.keys(keep)) delete keep[k]
      for (const a of d.items) keep[a.id] = d.level === 'similar' || d.recommended.includes(a.id)
      detail.value = d
      // The next group is usually next: load it in the background.
      const next = groups.value[position.value + 1]
      if (next && !cache.has(next.id)) fetchDetail(next.id).catch(() => {})
    } catch {
      if (id === currentId.value) detailFailed.value = true
    }
  },
  { immediate: true },
)
const items = computed(() => detail.value?.items ?? [])
const visibleItems = computed(() => (more.value ? items.value : items.value.slice(0, SHOWN)))
const different = computed(() => differing(items.value))
const showAll = useCookie<boolean>('cloudy_dupes_details', { default: () => false, sameSite: 'strict' })
const keepIds = computed(() => items.value.filter((a) => keep[a.id]).map((a) => a.id))
const trashIds = computed(() => items.value.filter((a) => !keep[a.id]).map((a) => a.id))
const frees = computed(() => items.value.filter((a) => !keep[a.id]).reduce((n, a) => n + a.frees, 0))
function setAll(value: boolean) {
  for (const a of items.value) keep[a.id] = value
}
function useRecommended() {
  for (const a of items.value) keep[a.id] = detail.value?.level === 'similar' || !!detail.value?.recommended.includes(a.id)
}
function toggle(id: string) {
  keep[id] = !keep[id]
}

let previewTimer: ReturnType<typeof setTimeout> | undefined
watch([keepIds, locationFrom], () => {
  clearTimeout(previewTimer)
  const d = detail.value
  if (!d || !trashIds.value.length) return void (preview.value = null)
  previewTimer = setTimeout(async () => {
    try {
      const p = await lens.previewDuplicate(d.id, keepIds.value, trashIds.value, locationFrom.value || null)
      if (detail.value?.id === d.id) preview.value = p
    } catch {
      preview.value = null
    }
  }, 150)
})
const locationConflict = computed(() => preview.value?.merge?.conflicts.find((c) => c.field === 'location') as { field: 'location'; options: { from: string; latitude: number; longitude: number; place: { name: string; region: string | null; country: string } | null }[] } | undefined)
const personConflicts = computed(() => (preview.value?.merge?.conflicts ?? []).filter((c) => c.field === 'person') as { field: 'person'; name: string; kept: string }[])
const placeName = usePlaceName()
const itemNumber = (id: string) => items.value.findIndex((a) => a.id === id) + 1

// --- actions ------------------------------------------------------------------------------------------
const busy = ref(false)
const undoNote = ref<{ title: string; token: string } | null>(null)
function done(title: string, token: string | null | undefined, groupId: string | null) {
  if (groupId) {
    cache.delete(groupId)
    if (overview.value) overview.value.groups = overview.value.groups.filter((g) => g.id !== groupId)
  }
  undoNote.value = token ? { title, token } : null
  toast.add({
    title,
    color: 'success',
    duration: 8000,
    actions: token ? [{ label: t('lens.dupes.undo'), icon: 'i-lucide-undo-2', color: 'neutral', variant: 'outline', onClick: () => undo(token) }] : undefined,
  })
  lens.changed()
  loadOverview()
}
async function resolve(opts: { stack?: boolean; trashAll?: boolean } = {}) {
  const d = detail.value
  if (!d || busy.value) return
  if (!keepIds.value.length && !opts.trashAll) return void (confirmTrashAll.value = true)
  busy.value = true
  const index = position.value
  try {
    const r = await lens.resolveDuplicate(d.id, {
      keep: keepIds.value,
      trash: trashIds.value,
      merge: merge.value,
      stack: !!opts.stack,
      location_from: locationFrom.value || null,
      trash_all: !!opts.trashAll,
    })
    confirmTrashAll.value = false
    const title = r.stacked
      ? t('lens.dupes.doneStacked', { count: r.kept }) + (r.trashed ? ` · ${t('lens.dupes.doneTrashed', { count: r.trashed })}` : '')
      : r.trashed
        ? t('lens.dupes.doneTrashed', { count: r.trashed })
        : t('lens.dupes.doneKept')
    done(title, r.undo, d.id)
    await nextTick()
    go(index)
  } catch (e) {
    toast.add({ title: errorText(e), color: 'error' })
    cache.delete(d.id)
  } finally {
    busy.value = false
  }
}
async function setState(state: 'skipped' | 'dismissed') {
  const d = detail.value
  if (!d || busy.value) return
  busy.value = true
  const index = position.value
  try {
    const r = await lens.duplicateState(d.id, state)
    if (state === 'skipped') {
      const g = overview.value?.groups.find((x) => x.id === d.id)
      if (g) g.state = 'skipped'
      toast.add({ title: t('lens.dupes.doneSkipped'), color: 'neutral' })
      go(index + 1)
    } else {
      done(t('lens.dupes.doneDismissed'), r.undo, d.id)
      await nextTick()
      go(index)
    }
  } catch (e) {
    toast.add({ title: errorText(e), color: 'error' })
  } finally {
    busy.value = false
  }
}
async function undo(token: string) {
  try {
    const r = await lens.undoDuplicates(token)
    undoNote.value = null
    toast.add({ title: t('lens.dupes.undone'), color: 'neutral' })
    cache.clear()
    lens.changed()
    await loadOverview()
    if (r.group) router.replace({ query: { ...route.query, group: r.group } })
  } catch (e) {
    toast.add({ title: errorText(e), color: 'error' })
  }
}
const confirmTrashAll = ref(false)

// --- bulk review --------------------------------------------------------------------------------------
const selected = ref(new Set<string>())
function toggleGroup(id: string) {
  const next = new Set(selected.value)
  if (next.has(id)) next.delete(id)
  else next.add(id)
  selected.value = next
}
const allSelected = computed(() => groups.value.length > 0 && groups.value.every((g) => selected.value.has(g.id)))
function toggleAllGroups() {
  selected.value = allSelected.value ? new Set() : new Set(groups.value.map((g) => g.id))
}
const bulkMode = ref<'recommended' | 'keep_all' | 'dismiss' | null>(null)
const chosenGroups = computed<LensDupGroupSummary[]>(() => (overview.value?.groups ?? []).filter((g) => selected.value.has(g.id)))
const bulkStats = computed(() => {
  const gs = chosenGroups.value
  const trash = bulkMode.value === 'recommended' ? gs.reduce((n, g) => n + g.trash_count, 0) : 0
  const items = gs.reduce((n, g) => n + g.count, 0)
  return { groups: gs.length, items, trash, keep: items - trash, frees: bulkMode.value === 'recommended' ? gs.reduce((n, g) => n + g.reclaimable, 0) : 0 }
})
async function runBulk() {
  if (!bulkMode.value) return
  busy.value = true
  try {
    const ids = chosenGroups.value.map((g) => g.id)
    let token: string | null = null
    let trashed = 0
    let resolved = 0
    for (let i = 0; i < ids.length; i += 200) {
      const r = await lens.resolveDuplicates(ids.slice(i, i + 200), bulkMode.value)
      token = r.undo ?? token
      trashed += r.trashed
      resolved += r.resolved
    }
    for (const id of ids) cache.delete(id)
    selected.value = new Set()
    bulkMode.value = null
    done(t('lens.dupes.doneBulk', { groups: resolved, count: trashed }), ids.length <= 200 ? token : null, null)
  } catch (e) {
    toast.add({ title: errorText(e), color: 'error' })
  } finally {
    busy.value = false
  }
}

// --- viewing and comparing ----------------------------------------------------------------------------
const comparing = ref<string | null>(null)
const viewing = ref<LensAsset | null>(null)
const railOpen = ref(false)
const shortcutsOpen = ref(false)
const modalOpen = computed(() => !!comparing.value || !!viewing.value || confirmTrashAll.value || !!bulkMode.value || shortcutsOpen.value || railOpen.value)

function onKey(e: KeyboardEvent) {
  if (modalOpen.value || (e.target as HTMLElement)?.closest('input, textarea, select, [role=dialog], [contenteditable]')) return
  const rtl = document.documentElement.dir === 'rtl'
  const k = e.key
  // Enter and Space belong to the focused control (a button, a link, a checkbox), never to the page.
  if ((k === 'Enter' || k === ' ') && (e.target as HTMLElement)?.closest('button, a, [role=radio], [role=checkbox], [role=tab], [role=menuitem]')) return
  if ((e.metaKey || e.ctrlKey) && k.toLowerCase() === 'z') {
    if (undoNote.value) undo(undoNote.value.token)
  } else if (e.metaKey || e.ctrlKey || e.altKey) return
  else if (k === 'ArrowRight') go(position.value + (rtl ? -1 : 1))
  else if (k === 'ArrowLeft') go(position.value + (rtl ? 1 : -1))
  else if (k === 'Home') go(0)
  else if (k === 'End') go(groups.value.length - 1)
  else if (/^[1-9]$/.test(k)) {
    const a = items.value[Number(k) - 1]
    if (a) toggle(a.id)
  } else if (k === 'a') setAll(true)
  else if (k === 't') setAll(false)
  else if (k === 'r') useRecommended()
  else if (k === 'Enter') resolve()
  else if (k === 'k' && keepIds.value.length >= 2) resolve({ stack: true })
  else if (k === 's') setState('skipped')
  else if (k === 'n') setState('dismissed')
  else if (k === 'f') comparing.value = items.value[0]?.id ?? null
  else if (k === 'i') showAll.value = !showAll.value
  else if (k === '?') shortcutsOpen.value = true
  else return
  e.preventDefault()
}
onMounted(() => window.addEventListener('keydown', onKey))
onBeforeUnmount(() => window.removeEventListener('keydown', onKey))

onMounted(loadOverview)
watch(level, () => {
  cache.clear()
  overview.value = null
  selected.value = new Set()
  loadOverview()
})
// While items are still being examined, new groups appear: refresh now and then.
let poll: ReturnType<typeof setInterval> | undefined
onMounted(() => {
  poll = setInterval(() => {
    if (document.visibilityState === 'visible' && overview.value?.pending && !busy.value && !modalOpen.value) loadOverview()
  }, 15000)
})
onBeforeUnmount(() => clearInterval(poll))

const counts = computed(() => {
  const c = overview.value?.counts ?? {}
  const lv = level.value
  const open = c[`${lv}:open`] ?? 0
  const skipped = c[`${lv}:skipped`] ?? 0
  const reviewed = (c[`${lv}:resolved`] ?? 0) + (c[`${lv}:dismissed`] ?? 0)
  return { open, skipped, reviewed, total: open + skipped + reviewed }
})
const reclaimable = computed(() => (overview.value?.groups ?? []).reduce((n, g) => n + g.reclaimable, 0))
const shortcuts = computed(() => [
  ['← →', t('lens.dupes.keys.navigate')],
  ['Home / End', t('lens.dupes.keys.ends')],
  ['1 – 9', t('lens.dupes.keys.toggle')],
  ['A', t('lens.dupes.keys.keepAll')],
  ['T', t('lens.dupes.keys.trashAll')],
  ['R', t('lens.dupes.keys.recommended')],
  ['Enter', t('lens.dupes.keys.resolve')],
  ['K', t('lens.dupes.keys.stack')],
  ['S', t('lens.dupes.keys.skip')],
  ['N', t('lens.dupes.keys.dismiss')],
  ['F', t('lens.dupes.keys.compare')],
  ['I', t('lens.dupes.keys.details')],
  [import.meta.client && /Mac|iPhone|iPad/.test(navigator.userAgent) ? '⌘ Z' : 'Ctrl Z', t('lens.dupes.keys.undo')],
  ['?', t('lens.dupes.keys.help')],
])
const actionLabel = computed(() => {
  const k = keepIds.value.length
  const tr = trashIds.value.length
  if (!tr) return t('lens.dupes.keepAllAction', { count: k })
  if (!k) return t('lens.dupes.trashAllAction', { count: tr })
  return t('lens.dupes.resolveAction', { keep: k, trash: tr })
})
</script>

<template>
  <LensGate>
    <LensFrame>
      <template #toolbar>
        <UButton icon="i-lucide-arrow-left" color="neutral" variant="ghost" class="rtl:rotate-180" to="/lens/utilities" :aria-label="$t('lens.utilities.title')" />
        <div class="me-auto min-w-0">
          <h1 class="truncate">{{ $t(level === 'similar' ? 'lens.utilities.similar' : 'lens.utilities.duplicates') }}</h1>
          <p v-if="overview" class="truncate text-xs text-(--ui-text-muted)">
            {{ $t('lens.dupes.toReview', { count: counts.open + counts.skipped }) }}<template v-if="level === 'duplicate' && reclaimable"> · {{ $t('lens.dupes.canFree', { size: f.bytes(reclaimable) }) }}</template>
          </p>
        </div>
        <UButton class="lg:hidden" color="neutral" variant="outline" icon="i-lucide-panel-left-open" @click="railOpen = true">{{ $t('lens.dupes.groups') }}</UButton>
        <UButton icon="i-lucide-keyboard" color="neutral" variant="ghost" class="hidden sm:inline-flex" :aria-label="$t('lens.dupes.keys.help')" @click="shortcutsOpen = true" />
      </template>

      <div class="mb-4 flex flex-wrap items-center gap-3">
        <div class="inline-flex rounded-lg bg-(--ui-bg-elevated) p-0.5" role="tablist" :aria-label="$t('lens.dupes.kind')">
          <NuxtLink
            v-for="lv in (['duplicate', 'similar'] as const)"
            :key="lv"
            role="tab"
            :aria-selected="level === lv"
            :to="{ query: { level: lv } }"
            replace
            class="rounded-md px-3 py-1.5 text-sm font-medium transition-colors outline-none focus-visible:ring-2 focus-visible:ring-(--ui-primary)"
            :class="level === lv ? 'bg-(--ui-bg) text-(--ui-text-highlighted) shadow-sm' : 'text-(--ui-text-muted) hover:text-(--ui-text)'"
          >
            {{ $t(lv === 'similar' ? 'lens.dupes.tabSimilar' : 'lens.dupes.tabDuplicates') }}
          </NuxtLink>
        </div>
        <p class="max-w-3xl text-sm text-(--ui-text-muted)">{{ $t(level === 'similar' ? 'lens.dupes.introSimilar' : 'lens.dupes.introDuplicates') }}</p>
        <div v-if="counts.total" class="ms-auto flex min-w-48 items-center gap-2 text-xs text-(--ui-text-muted)">
          <UProgress :model-value="counts.reviewed" :max="counts.total" size="xs" class="w-32" :aria-label="$t('lens.dupes.progress')" />
          <span class="tabular-nums">{{ $t('lens.dupes.reviewed', { done: counts.reviewed, total: counts.total }) }}</span>
        </div>
      </div>

      <div v-if="overview?.pending" class="mb-4 flex items-center gap-2 rounded-lg bg-(--ui-bg-elevated)/60 px-3 py-2 text-sm text-(--ui-text-muted)" role="status">
        <UIcon name="i-lucide-loader-circle" class="size-4 animate-spin" />{{ $t('lens.dupes.examining', { count: overview.pending }) }}
      </div>

      <div v-if="failed && !overview" class="py-24 text-center">
        <UIcon name="i-lucide-cloud-off" class="mx-auto size-8 text-(--ui-text-dimmed)" />
        <p class="mt-3 text-sm text-(--ui-text-muted)">{{ $t('common.unavailable') }}</p>
        <UButton class="mt-4" color="neutral" variant="outline" icon="i-lucide-rotate-ccw" @click="loadOverview">{{ $t('common.retry') }}</UButton>
      </div>
      <div v-else-if="!overview" class="flex justify-center py-24" role="status">
        <UIcon name="i-lucide-loader-circle" class="size-6 animate-spin text-(--ui-text-muted)" /><span class="sr-only">{{ $t('common.loading') }}</span>
      </div>
      <div v-else-if="!overview.groups.length" class="grid place-items-center py-20 text-center">
        <span class="grid size-16 place-items-center rounded-2xl bg-(--ui-bg-elevated)"><UIcon :name="level === 'similar' ? 'i-lucide-layers' : 'i-lucide-copy-check'" class="size-7 text-(--ui-text-muted)" /></span>
        <p class="mt-4 font-medium text-(--ui-text-highlighted)">{{ $t(level === 'similar' ? 'lens.dupes.noneSimilar' : 'lens.dupes.none') }}</p>
        <p class="mt-1 max-w-sm text-sm text-(--ui-text-muted)">{{ overview.pending ? $t('lens.dupes.noneYet') : counts.reviewed ? $t('lens.dupes.allReviewed', { count: counts.reviewed }) : $t('lens.dupes.noneHint') }}</p>
        <UButton v-if="undoNote" class="mt-5" color="neutral" variant="outline" icon="i-lucide-undo-2" @click="undo(undoNote.token)">{{ $t('lens.dupes.undo') }}</UButton>
      </div>

      <div v-else class="grid gap-5 lg:grid-cols-[17rem_minmax(0,1fr)]">
        <!-- Groups -->
        <aside class="sticky top-[calc(var(--cloudy-topbar)+1rem)] hidden h-[calc(100dvh-var(--cloudy-topbar)-2rem)] flex-col overflow-hidden rounded-xl ring-1 ring-(--ui-border) lg:flex" :aria-label="$t('lens.dupes.groups')">
          <LensDupesRailHeader v-model:filter="filter" :all-selected="allSelected" :counts="counts" :selected="selected.size" @toggle-all="toggleAllGroups" @bulk="(m) => (bulkMode = m)" :level="level" />
          <LensDupesRail :groups="groups" :current="currentId" :selected="selected" @open="(id) => router.replace({ query: { ...route.query, group: id } })" @toggle="toggleGroup" />
        </aside>
        <USlideover v-model:open="railOpen" side="left" :title="$t('lens.dupes.groups')" :ui="{ body: 'p-0 sm:p-0 flex flex-col' }">
          <template #body>
            <LensDupesRailHeader v-model:filter="filter" :all-selected="allSelected" :counts="counts" :selected="selected.size" @toggle-all="toggleAllGroups" @bulk="(m) => ((bulkMode = m), (railOpen = false))" :level="level" />
            <LensDupesRail :groups="groups" :current="currentId" :selected="selected" @open="(id) => ((railOpen = false), router.replace({ query: { ...route.query, group: id } }))" @toggle="toggleGroup" />
          </template>
        </USlideover>

        <!-- Review -->
        <section class="min-w-0" :aria-label="$t('lens.dupes.review')">
          <div class="sticky top-(--cloudy-topbar) z-10 -mx-1 mb-4 flex flex-wrap items-center gap-2 rounded-xl bg-(--ui-bg)/90 px-1 py-2 backdrop-blur">
            <div class="flex items-center">
              <UButton icon="i-lucide-chevron-first" color="neutral" variant="ghost" class="rtl:rotate-180" :disabled="position <= 0" :aria-label="$t('lens.dupes.first')" @click="go(0)" />
              <UButton icon="i-lucide-chevron-left" color="neutral" variant="ghost" class="rtl:rotate-180" :disabled="position <= 0" :aria-label="$t('lens.dupes.previous')" @click="go(position - 1)" />
              <span class="min-w-16 rounded-md bg-(--ui-bg-elevated) px-2 py-1 text-center text-sm font-medium tabular-nums" aria-live="polite">{{ $t('lens.dupes.position', { n: position + 1, total: groups.length }) }}</span>
              <UButton icon="i-lucide-chevron-right" color="neutral" variant="ghost" class="rtl:rotate-180" :disabled="position >= groups.length - 1" :aria-label="$t('lens.dupes.next')" @click="go(position + 1)" />
              <UButton icon="i-lucide-chevron-last" color="neutral" variant="ghost" class="rtl:rotate-180" :disabled="position >= groups.length - 1" :aria-label="$t('lens.dupes.last')" @click="go(groups.length - 1)" />
            </div>
            <div class="flex flex-wrap items-center gap-1">
              <UButton size="sm" color="neutral" variant="outline" icon="i-lucide-circle-check" @click="setAll(true)">{{ $t('lens.dupes.selectKeepAll') }}</UButton>
              <UButton v-if="level === 'duplicate'" size="sm" color="neutral" variant="outline" icon="i-lucide-badge-check" @click="useRecommended">{{ $t('lens.dupes.selectRecommended') }}</UButton>
              <UButton size="sm" color="neutral" variant="outline" icon="i-lucide-square-x" @click="setAll(false)">{{ $t('lens.dupes.selectTrashAll') }}</UButton>
            </div>
            <div class="ms-auto flex flex-wrap items-center gap-1">
              <UButton size="sm" color="neutral" variant="ghost" icon="i-lucide-maximize-2" :disabled="!items.length" @click="comparing = items[0]?.id ?? null">{{ $t('lens.dupes.compare') }}</UButton>
              <UButton size="sm" color="neutral" variant="ghost" icon="i-lucide-clock" :disabled="!detail || busy" @click="setState('skipped')">{{ $t('lens.dupes.skip') }}</UButton>
              <UButton size="sm" color="neutral" variant="ghost" icon="i-lucide-copy-x" :disabled="!detail || busy" @click="setState('dismissed')">{{ $t('lens.dupes.notDuplicates') }}</UButton>
              <UButton size="sm" color="neutral" variant="outline" icon="i-lucide-layers" :disabled="keepIds.length < 2 || busy" @click="resolve({ stack: true })">{{ $t('lens.dupes.stackKept', { count: keepIds.length }) }}</UButton>
              <UButton size="sm" :color="trashIds.length ? 'error' : 'success'" :icon="trashIds.length ? 'i-lucide-trash-2' : 'i-lucide-check'" :loading="busy" :disabled="!detail" @click="resolve()">{{ actionLabel }}</UButton>
            </div>
          </div>

          <div v-if="undoNote" class="mb-3 flex items-center gap-2 text-sm text-(--ui-text-muted)" role="status">
            <UIcon name="i-lucide-circle-check" class="size-4 text-(--ui-success)" />
            <span class="min-w-0 truncate">{{ undoNote.title }}</span>
            <UButton size="xs" color="neutral" variant="link" icon="i-lucide-undo-2" @click="undo(undoNote.token)">{{ $t('lens.dupes.undo') }}</UButton>
          </div>

          <div v-if="detailFailed" class="py-16 text-center text-sm text-(--ui-text-muted)">
            {{ $t('lens.dupes.groupGone') }}
            <UButton class="ms-2" size="xs" color="neutral" variant="outline" icon="i-lucide-rotate-ccw" @click="loadOverview">{{ $t('common.retry') }}</UButton>
          </div>
          <div v-else-if="!detail" class="grid gap-3 sm:grid-cols-2 xl:grid-cols-3" role="status">
            <div v-for="n in 3" :key="n" class="h-96 animate-pulse rounded-xl bg-(--ui-bg-elevated)" />
            <span class="sr-only">{{ $t('common.loading') }}</span>
          </div>
          <template v-else>
            <!-- What resolving does -->
            <div v-if="trashIds.length" class="mb-4 rounded-xl bg-(--ui-bg-elevated)/60 p-3 text-sm ring-1 ring-(--ui-border)">
              <p class="flex flex-wrap items-center gap-x-2 gap-y-1">
                <UIcon name="i-lucide-info" class="size-4 text-(--ui-text-muted)" />
                <span>{{ $t('lens.dupes.summary', { trash: trashIds.length, keep: keepIds.length }) }}</span>
                <span v-if="preview && preview.motion_parts" class="text-(--ui-text-muted)">{{ $t('lens.dupes.motionParts', { count: preview.motion_parts }) }}</span>
                <span class="text-(--ui-text-muted)">{{ frees ? $t('lens.dupes.freesAfterTrash', { size: f.bytes(frees) }) : $t('lens.dupes.freesNothingShared') }}</span>
              </p>
              <div v-if="preview?.merge" class="mt-3 border-t border-(--ui-border) pt-3">
                <USwitch v-model="merge" :label="$t('lens.dupes.mergeLabel', { n: itemNumber(keepIds[0]!) })" :description="$t('lens.dupes.mergeHint')" />
                <ul v-if="merge" class="mt-2 space-y-1 ps-11 text-(--ui-text-toned)">
                  <li v-if="preview.merge.albums.length" class="flex gap-2"><UIcon name="i-lucide-book-image" class="mt-0.5 size-4 shrink-0" />{{ $t('lens.dupes.mergeAlbums', { albums: preview.merge.albums.filter((a) => a.allowed).map((a) => a.title).join(', ') || '—' }) }}<span v-if="preview.merge.albums.some((a) => !a.allowed)" class="text-(--ui-warning)"> · {{ $t('lens.dupes.mergeAlbumsReadOnly', { count: preview.merge.albums.filter((a) => !a.allowed).length }) }}</span></li>
                  <li v-if="preview.merge.favorite" class="flex gap-2"><UIcon name="i-lucide-heart" class="mt-0.5 size-4 shrink-0" />{{ $t('lens.dupes.mergeFavorite') }}</li>
                  <li v-if="preview.merge.location" class="flex gap-2"><UIcon name="i-lucide-map-pin" class="mt-0.5 size-4 shrink-0" />{{ $t('lens.dupes.mergeLocation', { place: preview.merge.location.place ? placeName(preview.merge.location.place) : `${preview.merge.location.latitude.toFixed(4)}, ${preview.merge.location.longitude.toFixed(4)}`, n: itemNumber(preview.merge.location.from) }) }}</li>
                  <li v-if="preview.merge.people.length" class="flex gap-2"><UIcon name="i-lucide-users-round" class="mt-0.5 size-4 shrink-0" />{{ $t('lens.dupes.mergePeople', { names: preview.merge.people.map((p) => p.name).join(', ') }) }}</li>
                  <li v-if="preview.merge.unmatched_people.length" class="flex gap-2 text-(--ui-text-muted)"><UIcon name="i-lucide-user-x" class="mt-0.5 size-4 shrink-0" />{{ $t('lens.dupes.mergePeopleUnmatched', { names: preview.merge.unmatched_people.map((p) => p.name).join(', ') }) }}</li>
                  <li v-for="c in personConflicts" :key="c.name" class="flex gap-2 text-(--ui-warning)"><UIcon name="i-lucide-triangle-alert" class="mt-0.5 size-4 shrink-0" />{{ $t('lens.dupes.conflictPerson', { name: c.name, kept: c.kept }) }}</li>
                  <li v-if="!preview.merge.albums.length && !preview.merge.favorite && !preview.merge.location && !preview.merge.people.length && !locationConflict" class="text-(--ui-text-muted)">{{ $t('lens.dupes.mergeNothing') }}</li>
                </ul>
                <fieldset v-if="merge && locationConflict" class="mt-2 ps-11">
                  <legend class="flex items-center gap-2 text-(--ui-warning)"><UIcon name="i-lucide-triangle-alert" class="size-4" />{{ $t('lens.dupes.conflictLocation') }}</legend>
                  <URadioGroup
                    v-model="locationFrom"
                    class="mt-1"
                    :items="[{ value: '', label: $t('lens.dupes.locationNone') }, ...locationConflict.options.map((o) => ({ value: o.from, label: `#${itemNumber(o.from)} · ${o.place ? placeName(o.place) : `${o.latitude.toFixed(4)}, ${o.longitude.toFixed(4)}`}` }))]"
                  />
                </fieldset>
              </div>
              <p v-if="preview?.merge?.links" class="mt-2 flex items-center gap-2 text-(--ui-warning)"><UIcon name="i-lucide-link" class="size-4" />{{ $t('lens.dupes.linksWarning', { count: preview.merge.links }) }}</p>
              <p v-else-if="items.some((a) => !keep[a.id] && a.links)" class="mt-2 flex items-center gap-2 text-(--ui-warning)"><UIcon name="i-lucide-link" class="size-4" />{{ $t('lens.dupes.linksWarning', { count: items.filter((a) => !keep[a.id]).reduce((n, a) => n + a.links, 0) }) }}</p>
            </div>

            <div class="grid gap-3" :style="{ gridTemplateColumns: `repeat(auto-fill, minmax(min(100%, ${visibleItems.length > 3 ? 17 : 20}rem), 1fr))` }">
              <LensDupesCard
                v-for="(a, i) in visibleItems"
                :key="a.id"
                :item="a"
                :index="i"
                :keep="!!keep[a.id]"
                :fields="fields"
                :different="different"
                :show-all="showAll"
                :level="detail.level"
                @toggle="toggle(a.id)"
                @set="(v: boolean) => (keep[a.id] = v)"
                @compare="comparing = a.id"
                @open="viewing = a"
              />
            </div>
            <div class="mt-4 flex flex-wrap items-center justify-center gap-2">
              <UButton v-if="items.length > SHOWN && !more" color="neutral" variant="outline" @click="more = true">{{ $t('lens.dupes.showMoreItems', { count: items.length - SHOWN }) }}</UButton>
              <UButton color="neutral" variant="ghost" :icon="showAll ? 'i-lucide-chevrons-down-up' : 'i-lucide-chevrons-up-down'" :aria-pressed="showAll" @click="showAll = !showAll">
                {{ showAll ? $t('lens.dupes.fewerDetails') : $t('lens.dupes.allDetails') }}
              </UButton>
            </div>
          </template>
        </section>
      </div>

      <LensDupesCompare
        v-if="comparing && detail"
        :items="items"
        :keep="keep"
        :start="comparing"
        @close="comparing = null"
        @set="(id: string, v: boolean) => (keep[id] = v)"
      />
      <LensViewer v-if="viewing" :asset="viewing" :list="items" view="timeline" @close="viewing = null" @navigate="(a: LensAsset) => (viewing = a)" @changed="() => { cache.clear(); loadOverview() }" />

      <UModal v-model:open="confirmTrashAll" :title="$t('lens.dupes.trashAllTitle', { count: items.length })" :description="$t('lens.dupes.trashAllBody')">
        <template #footer>
          <div class="flex w-full justify-end gap-2">
            <UButton color="neutral" variant="ghost" @click="confirmTrashAll = false">{{ $t('common.cancel') }}</UButton>
            <UButton color="error" icon="i-lucide-trash-2" :loading="busy" @click="resolve({ trashAll: true })">{{ $t('lens.dupes.trashAllConfirm', { count: items.length }) }}</UButton>
          </div>
        </template>
      </UModal>
      <UModal :open="!!bulkMode" :title="$t(`lens.dupes.bulkTitle.${bulkMode || 'recommended'}`, { count: bulkStats.groups })" @update:open="(v: boolean) => !v && (bulkMode = null)">
        <template #body>
          <dl class="grid grid-cols-2 gap-3 text-sm sm:grid-cols-4">
            <div class="rounded-lg bg-(--ui-bg-elevated) p-3"><dt class="text-xs text-(--ui-text-muted)">{{ $t('lens.dupes.bulkGroups') }}</dt><dd class="text-lg font-semibold tabular-nums">{{ f.number(bulkStats.groups) }}</dd></div>
            <div class="rounded-lg bg-(--ui-bg-elevated) p-3"><dt class="text-xs text-(--ui-text-muted)">{{ $t('lens.dupes.bulkKept') }}</dt><dd class="text-lg font-semibold tabular-nums">{{ f.number(bulkStats.keep) }}</dd></div>
            <div class="rounded-lg bg-(--ui-bg-elevated) p-3"><dt class="text-xs text-(--ui-text-muted)">{{ $t('lens.dupes.bulkTrashed') }}</dt><dd class="text-lg font-semibold tabular-nums" :class="bulkStats.trash ? 'text-(--ui-error)' : ''">{{ f.number(bulkStats.trash) }}</dd></div>
            <div class="rounded-lg bg-(--ui-bg-elevated) p-3"><dt class="text-xs text-(--ui-text-muted)">{{ $t('lens.dupes.bulkFrees') }}</dt><dd class="text-lg font-semibold tabular-nums">{{ f.bytes(bulkStats.frees) }}</dd></div>
          </dl>
          <p class="mt-4 text-sm text-(--ui-text-muted)">{{ $t(`lens.dupes.bulkBody.${bulkMode || 'recommended'}`) }}</p>
        </template>
        <template #footer>
          <div class="flex w-full justify-end gap-2">
            <UButton color="neutral" variant="ghost" @click="bulkMode = null">{{ $t('common.cancel') }}</UButton>
            <UButton :color="bulkMode === 'recommended' && bulkStats.trash ? 'error' : 'primary'" :loading="busy" @click="runBulk">{{ $t(`lens.dupes.bulkConfirm.${bulkMode || 'recommended'}`, { count: bulkStats.groups }) }}</UButton>
          </div>
        </template>
      </UModal>
      <UModal v-model:open="shortcutsOpen" :title="$t('lens.dupes.keys.help')">
        <template #body>
          <dl class="grid grid-cols-[auto_1fr] gap-x-4 gap-y-2 text-sm">
            <template v-for="[key, label] in shortcuts" :key="key">
              <dt><UKbd>{{ key }}</UKbd></dt>
              <dd class="text-(--ui-text-toned)">{{ label }}</dd>
            </template>
          </dl>
        </template>
      </UModal>
    </LensFrame>
  </LensGate>
</template>
