<script setup lang="ts">
import type { TrashStatus } from '~/composables/useLens'
import { isProblem } from '~/utils/problem'
import { isMediaFile } from '~/composables/useUploads'
import type { LensAsset, LensBucket, LensView } from '~/utils/types'

// One Lens collection (the timeline, favorites, archive, trash, an album, the locked folder or a partner's
// library): loading by month, selection with bulk actions, uploads (button and drag and drop) and the viewer.
// In a shared album, `role` limits what the caller may do; actions apply only to their own items. A
// partner's library is read-only; locked-folder items can only be moved out or deleted forever.
const props = withDefaults(defineProps<{ view: LensView; albumId?: string | null; title: string; role?: 'owner' | 'contributor' | 'viewer'; focus?: boolean }>(), {
  albumId: null,
  role: 'owner',
})
const lens = useLens()
const uploads = useUploads()
const toast = useToast()
const errorText = useErrorText()
const { t } = useI18n()

const buckets = ref<LensBucket[] | null>(null)
// Months are replaced, never changed in place: kept shallow and raw, so a month of hundreds of items is
// not turned into reactive proxies item by item (measured: that was most of a frame while scrolling).
const months = shallowReactive<Record<string, LensAsset[] | undefined>>({})
const loading = new Set<string>()
const failed = ref(false)
const selected = ref(new Set<string>())
const anchor = ref<string | null>(null)
const viewing = ref<LensAsset | null>(null)
// Deep link (?asset=<id>, from Home and notifications): open that photo in the viewer.
{
  const route = useRoute()
  const id = route.query.asset
  if (typeof id === 'string' && id) {
    onMounted(async () => {
      viewing.value = (await useLens().asset(id).catch(() => null)) as LensAsset | null
      useRouter().replace({ query: { ...route.query, asset: undefined } })
    })
  }
}
const picking = ref<string[] | null>(null)
const locating = ref<string[] | null>(null)
const confirmDelete = ref<string[] | null>(null)
const confirmEmpty = ref(false)
const dropping = ref(false)
const fileInput = ref<HTMLInputElement>()
const folderInput = ref<HTMLInputElement>()
let loadedAt = 0

const total = computed(() => buckets.value?.reduce((n, b) => n + b.count, 0) ?? 0)
const flat = computed(() => (buckets.value ?? []).flatMap((b) => months[b.month] ?? []))
// Design 10: "46 éléments · triés du plus récent au plus ancien" (date order applies to the dated views).
const meta = computed(() => {
  const n = t('lens.itemsCount', total.value)
  if (props.view === 'locked') return `${n} · ${t('lens.locked.onlyHere')}`
  return props.view === 'trash' ? n : `${n} · ${t('lens.sortedNewest')}`
})
const canUpload = computed(() => props.view === 'timeline' || props.view === 'favorites' || (props.view === 'album' && props.role !== 'viewer'))

// Month requests: at most three at a time, the most recently asked first, so after rapid jumps the month
// on screen comes before the months passed on the way (which still arrive, for scrolling back). An answer
// for a view that has since changed is dropped.
const MONTH_LANES = 3
let active = 0
let generation = 0
const queued: Array<() => void> = []
const slot = () => (active < MONTH_LANES ? (active++, Promise.resolve()) : new Promise<void>((go) => queued.push(go)))
function release() {
  const next = queued.pop()
  if (next) next() // hands its lane on
  else active--
}
// The timeline's months close to the window. A month passed at speed is dropped if its turn comes after it left;
// one that failed is asked again while it stays close (its section would otherwise stay empty until a scroll).
let near = new Set<string>()
const failures = new Map<string, number>()
const RETRY_MS = [1000, 3000, 10_000, 30_000]
const retries = new Set<ReturnType<typeof setTimeout>>()
onBeforeUnmount(() => retries.forEach(clearTimeout))
function retryMonth(month: string) {
  const n = failures.get(month) ?? 0
  failures.set(month, n + 1)
  const timer = setTimeout(() => {
    retries.delete(timer)
    if (near.has(month) && !months[month]) fetchMonth(month, true)
  }, RETRY_MS[Math.min(n, RETRY_MS.length - 1)])
  retries.add(timer)
}
async function fetchMonth(month: string, onlyNear = false) {
  if (loading.has(month)) return
  loading.add(month)
  const mine = generation
  await slot()
  try {
    if (mine !== generation || (onlyNear && !near.has(month))) return
    const { items } = await lens.month(month, props.view, props.albumId)
    if (mine === generation) months[month] = markRaw(items)
    failures.delete(month)
  } catch {
    if (mine === generation) retryMonth(month)
  } finally {
    release()
    if (mine === generation) loading.delete(month)
  }
}

// Reloads the months shown so far (after a change, or when links get old).
async function load() {
  try {
    const answer = await lens.buckets(props.view, props.albumId)
    const keep = new Set(answer.buckets.map((b) => b.month))
    const reload = Object.keys(months).filter((m) => keep.has(m))
    for (const m of Object.keys(months)) if (!keep.has(m)) delete months[m]
    await Promise.all(reload.map((m) => ((loading.delete(m), fetchMonth(m)))))
    buckets.value = answer.buckets
    failed.value = false
    loadedAt = Date.now()
    const present = new Set(flat.value.map((a) => a.id))
    selected.value = new Set([...selected.value].filter((id) => present.has(id)))
  } catch {
    failed.value = true
  }
}
// The first months are what the start-up or space-switch logo waits for.
const splash = useSplash()
onMounted(() => splash.hold(load()))
watch(lens.revision, load)
watch(() => [props.view, props.albumId], () => {
  generation++
  loading.clear()
  failures.clear()
  for (const m of Object.keys(months)) delete months[m]
  buckets.value = null
  selected.value = new Set()
  load()
})

// New uploads are processed in the background: refresh the months that still wait for it.
let timer: ReturnType<typeof setInterval> | undefined
onMounted(() => {
  timer = setInterval(() => {
    if (document.visibilityState !== 'visible') return
    if (Date.now() - loadedAt > 3 * 3600_000) return void load() // derived links last 6 to 12 hours
    const waiting = Object.entries(months).filter(([, items]) => items?.some((a) => a.processing === 'pending'))
    for (const [m] of waiting.slice(0, 2)) {
      loading.delete(m)
      fetchMonth(m)
    }
  }, 4000)
})
onBeforeUnmount(() => clearInterval(timer))

// --- selection ---
// Shift + click selects from the anchor (the last item selected) to the clicked item in gallery order,
// across days, months and years, including months not loaded yet (fetched on the click only). If the
// clicked item is already selected, the range is cleared instead (Immich's rule). While Shift is held, the
// range is previewed (useRangePreview); the preview never changes the selection.
const ranks = computed(() => new Map(flat.value.map((a, i) => [a.id, i])))
const range = useRangePreview({
  selected,
  anchor,
  rank: (id) => ranks.value.get(id),
  enabled: () => !viewing.value && !picking.value && !locating.value,
})
function monthOf(id: string) {
  return (buckets.value ?? []).findIndex((b) => months[b.month]?.some((a) => a.id === id))
}
async function toggle(asset: LensAsset, shift: boolean) {
  const from = anchor.value
  const remove = selected.value.has(asset.id)
  if (shift && from && from !== asset.id) {
    const a = monthOf(from)
    const b = monthOf(asset.id)
    if (a >= 0 && b >= 0) {
      const missing = (buckets.value ?? []).slice(Math.min(a, b) + 1, Math.max(a, b)).map((x) => x.month).filter((m) => !months[m])
      try {
        await Promise.all(missing.map(async (m) => {
          const { items } = await lens.month(m, props.view, props.albumId)
          if (!months[m]) months[m] = markRaw(items)
        }))
      } catch (e) {
        return void toast.add({ title: errorText(e), color: 'error' })
      }
      const list = flat.value
      const i = list.findIndex((x) => x.id === from)
      const j = list.findIndex((x) => x.id === asset.id)
      if (i >= 0 && j >= 0) {
        const next = new Set(selected.value)
        for (const x of list.slice(Math.min(i, j), Math.max(i, j) + 1)) (remove ? next.delete(x.id) : next.add(x.id))
        selected.value = next
        anchor.value = remove ? null : asset.id
        return
      }
    }
  }
  const next = new Set(selected.value)
  if (remove) next.delete(asset.id)
  else next.add(asset.id)
  anchor.value = remove ? null : asset.id
  selected.value = next
}
// A day's selection circle: selects the whole day, or clears it when it is all selected.
function toggleMany(ids: string[]) {
  const next = new Set(selected.value)
  const all = ids.every((id) => next.has(id))
  for (const id of ids) (all ? next.delete(id) : next.add(id))
  selected.value = next
}
function clear() {
  selected.value = new Set()
  anchor.value = null
}
function onKey(e: KeyboardEvent) {
  if (e.defaultPrevented || viewing.value || picking.value || (e.target as HTMLElement)?.closest('input, textarea, [role=dialog]')) return
  // Escape closes an open menu or dialog first (the selection's Correct menu, confirmations), not the selection.
  if (e.key === 'Escape' && selected.value.size && !document.querySelector('[role=menu], [role=dialog]')) clear()
  if ((e.metaKey || e.ctrlKey) && e.key === 'a') {
    e.preventDefault()
    selected.value = new Set(flat.value.map((a) => a.id))
  }
  if (e.key === 'Delete' && selected.value.size && !['trash', 'locked', 'partner'].includes(props.view) && ownSelection.value) bulk('trash')
}
onMounted(() => window.addEventListener('keydown', onKey))
onBeforeUnmount(() => window.removeEventListener('keydown', onKey))

const chosen = computed(() => flat.value.filter((a) => selected.value.has(a.id)))
const allFavorite = computed(() => chosen.value.length > 0 && chosen.value.every((a) => a.favorite))
const videoSource = useVideoSource() // several videos at once: where they come from (D-217)
const ownSelection = computed(() => chosen.value.every((a) => a.mine !== false))
// One photo or video downloads as itself; several, a Live Photo or a whole album as one ZIP.
const downloading = ref(false)
async function download(body: { ids?: string[]; album?: string }) {
  downloading.value = true
  try {
    startDownload((await lens.archive(body)).url)
  } catch (e) {
    toast.add({ title: errorText(e), color: 'error' })
  } finally {
    downloading.value = false
  }
}
const canRemove = computed(() => props.view === 'album' && (props.role === 'owner' || (props.role === 'contributor' && ownSelection.value)))

// Locked folder (design 34, 35): moving in needs a PIN (set up on the folder's page), moving out needs it
// unlocked; deleting there skips the trash, which would show the items outside the folder.
async function moveLocked(into: boolean, ids = [...selected.value]) {
  try {
    const { changed } = await lens.moveLocked(ids, into)
    toast.add({ title: t(into ? 'lens.locked.movedIn' : 'lens.locked.movedOut', { count: changed }), color: 'success', icon: into ? 'i-lucide-lock' : 'i-lucide-lock-open' })
    clear()
    lens.changed()
  } catch (e) {
    const code = isProblem(e) ? e.code : null
    if (code === 'locked_folder_not_set_up') {
      toast.add({ title: t('lens.locked.setUpFirst'), color: 'neutral', icon: 'i-lucide-shield', actions: [{ label: t('lens.locked.setUp'), color: 'neutral', variant: 'outline', onClick: () => { navigateTo('/lens/locked') } }] })
    } else toast.add({ title: errorText(e), color: 'error' })
  }
}
async function deleteForever(ids: string[]) {
  if (props.view !== 'locked') return bulk('delete', ids)
  try {
    const { deleted } = await lens.deleteLocked(ids)
    toast.add({ title: t('lens.done.delete', { count: deleted }), color: 'success' })
    clear()
    confirmDelete.value = null
    lens.changed()
  } catch (e) {
    toast.add({ title: errorText(e), color: 'error' })
  }
}

async function bulk(action: 'favorite' | 'unfavorite' | 'archive' | 'unarchive' | 'trash' | 'restore' | 'delete', ids = [...selected.value]) {
  try {
    for (let i = 0; i < ids.length; i += 500) await lens.bulk(ids.slice(i, i + 500), action)
    // Trash and archive can be undone from their confirmation (as on the iPhone).
    const undo = ({ trash: 'restore', archive: 'unarchive' } as const)[action as 'trash' | 'archive']
    if (!['favorite', 'unfavorite'].includes(action)) {
      toast.add({
        title: t(`lens.done.${action}`, { count: ids.length }),
        color: 'success',
        ...(undo ? { actions: [{ label: t('common.undo'), icon: 'i-lucide-undo-2', color: 'neutral' as const, variant: 'outline' as const, onClick: () => { void bulk(undo, ids) } }] } : {}),
      })
    }
    clear()
    confirmDelete.value = null
    lens.changed()
  } catch (e) {
    toast.add({ title: errorText(e), color: 'error' })
  }
}
// Stack the selection under its first item (in timeline order); Undo unstacks it again. When the selection
// holds a stack, the other items join it and its main photo stays.
async function stackSelection() {
  const items = flat.value.filter((a) => selected.value.has(a.id))
  const ids = items.map((a) => a.id)
  const joins = items.some((a) => a.stack && a.stack.count > 1)
  try {
    const stack = await lens.createStack(ids, joins ? null : ids[0])
    clear()
    lens.changed()
    toast.add({
      title: t('lens.stack.created', { count: stack.count }),
      color: 'success',
      actions: [{ label: t('lens.stack.unstack'), icon: 'i-lucide-ungroup', color: 'neutral', variant: 'outline', onClick: async () => {
        await lens.unstack(stack.id).catch((e) => toast.add({ title: errorText(e), color: 'error' }))
        lens.changed()
      } }],
    })
  } catch (e) {
    toast.add({ title: errorText(e), color: 'error' })
  }
}
// Stacks in the selection (shown by their main photo): unstack them all; every photo returns to its place
// in the timeline, nothing else changes.
const selectedStacks = computed(() => [...new Set(flat.value.filter((a) => selected.value.has(a.id) && a.stack && a.stack.count > 1).map((a) => a.stack!.id))])
async function unstackSelection() {
  const ids = selectedStacks.value
  try {
    await Promise.all(ids.map((id) => lens.unstack(id)))
    clear()
    lens.changed()
    toast.add({ title: ids.length > 1 ? t('lens.stack.done.unstackMany', { count: ids.length }) : t('lens.stack.done.unstack'), color: 'success' })
  } catch (e) {
    lens.changed()
    toast.add({ title: errorText(e), color: 'error' })
  }
}
async function removeFromAlbum() {
  if (!props.albumId) return
  try {
    const { removed } = await lens.removeFromAlbum(props.albumId, [...selected.value])
    toast.add({ title: t('lens.done.removed', { count: removed }), color: 'success' })
    clear()
    lens.changed()
  } catch (e) {
    toast.add({ title: errorText(e), color: 'error' })
  }
}
// Emptying the trash runs on the server in the background: the page follows its progress and may be closed.
const purge = ref<TrashStatus | null>(null)
let purgeTimer: ReturnType<typeof setTimeout> | undefined
async function followPurge() {
  clearTimeout(purgeTimer)
  try {
    const before = purge.value?.remaining
    // A finished deletion reports total 0 (nothing is running any more): the count is the last one seen.
    const total = purge.value?.total || 0
    purge.value = await lens.trashStatus()
    if (purge.value.deleting) {
      if (before !== undefined && before !== purge.value.remaining) lens.changed()
      purgeTimer = setTimeout(followPurge, 3000)
    } else if (before !== undefined) {
      toast.add({ title: t('lens.done.delete', { count: total }), color: 'success' })
      lens.changed()
    }
  } catch {
    purgeTimer = setTimeout(followPurge, 10000)
  }
}
async function emptyTrash() {
  try {
    purge.value = await lens.emptyTrash()
    confirmEmpty.value = false
    followPurge()
  } catch (e) {
    toast.add({ title: errorText(e), color: 'error' })
  }
}
onMounted(() => { if (props.view === 'trash') followPurge() })
onBeforeUnmount(() => clearTimeout(purgeTimer))

// --- uploads ---
function upload(files: File[]) {
  const media = files.filter(isMediaFile)
  if (media.length < files.length) toast.add({ title: t('lens.upload.skipped', { count: files.length - media.length }), color: 'warning' })
  if (media.length) uploads.addToLens(media, props.view === 'album' ? props.albumId ?? null : null)
}
function onPick(e: Event) {
  const input = e.target as HTMLInputElement
  upload([...(input.files ?? [])])
  input.value = ''
}
const hasFiles = (e: DragEvent) => !!e.dataTransfer?.types.includes('Files')
function onDragOver(e: DragEvent) {
  if (!canUpload.value || !hasFiles(e)) return
  e.preventDefault()
  dropping.value = true
}
function onDrop(e: DragEvent) {
  dropping.value = false
  if (!canUpload.value || !hasFiles(e)) return
  e.preventDefault()
  upload([...(e.dataTransfer?.files ?? [])])
}

function nearEnd() {
  const next = buckets.value?.find((b) => !months[b.month])
  if (next) fetchMonth(next.month)
}

const empty = computed(() => ({
  timeline: { icon: 'i-lucide-images', title: t('lens.empty.timeline'), hint: t('lens.empty.timelineHint') },
  day: { icon: 'i-lucide-folder', title: t('lens.folders.emptyDay'), hint: '' },
  favorites: { icon: 'i-lucide-heart', title: t('lens.empty.favorites'), hint: t('lens.empty.favoritesHint') },
  archive: { icon: 'i-lucide-archive', title: t('lens.empty.archive'), hint: t('lens.empty.archiveHint') },
  trash: { icon: 'i-lucide-trash-2', title: t('lens.empty.trash'), hint: t('lens.empty.trashHint') },
  album: { icon: 'i-lucide-book-image', title: t('lens.empty.album'), hint: t('lens.empty.albumHint') },
  person: { icon: 'i-lucide-user-round', title: t('lens.empty.person'), hint: t('lens.empty.personHint') },
  locked: { icon: 'i-lucide-shield', title: t('lens.locked.empty'), hint: t('lens.locked.emptyHint') },
  partner: { icon: 'i-lucide-images', title: t('lens.partners.empty'), hint: '' },
})[props.view])
</script>

<template>
  <LensFrame :focus="focus" :selecting="selected.size > 0">
    <!-- Design 10 and 11: the page's actions sit in the top bar, which the selection bar replaces. -->
    <template #actions>
      <LensDensityControl v-if="total" />
      <UButton v-if="view === 'album' && albumId && total" icon="i-lucide-download" color="neutral" variant="ghost" size="lg" :loading="downloading" :aria-label="$t('lens.actions.downloadAlbum')" @click="download({ album: albumId })" />
      <UButton v-if="view === 'trash' && total && !purge?.deleting" icon="i-lucide-trash" color="error" variant="soft" size="lg" @click="confirmEmpty = true">{{ $t('lens.actions.emptyTrash') }}</UButton>
      <UButton v-if="canUpload" icon="i-lucide-folder-up" color="neutral" variant="outline" size="lg" square class="hidden size-11 justify-center rounded-control lg:inline-flex" :aria-label="$t('lens.actions.uploadFolder')" @click="folderInput?.click()" />
      <UButton v-if="canUpload" icon="i-lucide-upload" size="lg" class="rounded-control px-4 shadow-[0_6px_16px_var(--cloudy-shadow)]" :aria-label="$t('lens.actions.upload')" @click="fileInput?.click()"><span class="hidden sm:inline">{{ $t('lens.actions.upload') }}</span></UButton>
    </template>
    <!-- Phones (design 05-lens-photos): importing is a floating button. -->
    <template v-if="canUpload" #fab>
      <UButton icon="i-lucide-upload" size="xl" square class="size-14 justify-center rounded-2xl shadow-[0_12px_28px_var(--cloudy-shadow)]" :aria-label="$t('lens.actions.upload')" @click="fileInput?.click()" />
    </template>
    <template #selection>
      <div class="flex min-w-0 flex-1 items-center gap-1 sm:gap-2" role="toolbar" :aria-label="$t('lens.selected', { count: selected.size })">
        <UButton icon="i-lucide-x" color="neutral" variant="ghost" size="lg" :aria-label="$t('lens.clearSelection')" @click="clear" />
        <p class="me-auto shrink-0 whitespace-nowrap font-title text-xl font-semibold tracking-[-0.02em] text-(--ui-text-highlighted)" aria-live="polite">{{ $t('lens.selectedTitle', selected.size) }}</p>
        <!-- Phones: actions that do not fit scroll sideways; Close and the count stay in place. -->
        <div class="flex min-w-0 items-center gap-1 overflow-x-auto [scrollbar-width:none] sm:gap-2">
        <template v-if="view === 'trash'">
          <UButton icon="i-lucide-undo-2" color="neutral" variant="ghost" @click="bulk('restore')"><span class="hidden sm:inline">{{ $t('lens.actions.restore') }}</span></UButton>
          <UButton icon="i-lucide-trash" color="error" variant="ghost" @click="confirmDelete = [...selected]"><span class="hidden sm:inline">{{ $t('lens.actions.deleteForever') }}</span></UButton>
        </template>
        <template v-else-if="view === 'locked'">
          <UButton icon="i-lucide-lock-open" color="neutral" variant="ghost" @click="moveLocked(false)"><span class="hidden sm:inline">{{ $t('lens.locked.moveOut') }}</span></UButton>
          <UButton icon="i-lucide-download" color="neutral" variant="ghost" :loading="downloading" :aria-label="$t('lens.actions.download')" @click="download({ ids: [...selected] })" />
          <UButton icon="i-lucide-trash" color="error" variant="ghost" @click="confirmDelete = [...selected]"><span class="hidden sm:inline">{{ $t('lens.actions.deleteForever') }}</span></UButton>
        </template>
        <template v-else-if="view === 'partner'">
          <UButton icon="i-lucide-download" color="neutral" variant="ghost" :loading="downloading" @click="download({ ids: [...selected] })">{{ $t('lens.actions.download') }}</UButton>
        </template>
        <template v-else>
          <template v-if="ownSelection">
            <UButton color="neutral" variant="ghost" square :aria-label="allFavorite ? $t('lens.actions.unfavorite') : $t('lens.actions.favorite')" @click="bulk(allFavorite ? 'unfavorite' : 'favorite')"><LensHeart :filled="allFavorite" class="size-5" /></UButton>
            <UButton icon="i-lucide-book-plus" color="neutral" variant="ghost" :aria-label="$t('lens.actions.addToAlbum')" @click="picking = [...selected]"><span class="hidden xl:inline">{{ $t('lens.actions.addToAlbum') }}</span></UButton>
            <UButton icon="i-lucide-map-pin-pen" color="neutral" variant="ghost" :aria-label="$t('lens.location.setForSelection')" @click="locating = [...selected]" />
            <UDropdownMenu v-if="chosen.length && chosen.every((a) => a.kind === 'video')" :items="videoSource.items(null, async (s) => { if (await videoSource.answer([...selected], s)) clear() })">
              <UButton icon="i-lucide-map-pinned" color="neutral" variant="ghost" :aria-label="$t('lens.source.set')" />
            </UDropdownMenu>
            <UButton v-if="selected.size > 1" icon="i-lucide-layers" color="neutral" variant="ghost" :aria-label="$t('lens.stack.create')" @click="stackSelection" />
            <UButton v-if="selectedStacks.length" icon="i-lucide-ungroup" color="neutral" variant="ghost" :aria-label="$t('lens.stack.unstack')" @click="unstackSelection"><span class="hidden lg:inline">{{ $t('lens.stack.unstack') }}</span></UButton>
            <UButton icon="i-lucide-lock" color="neutral" variant="ghost" :aria-label="$t('lens.locked.moveIn')" @click="moveLocked(true)" />
          </template>
          <!-- A person's photos: corrections of this person's faces in the selection (people/[id].vue). -->
          <slot v-if="ownSelection" name="selection-actions" :ids="[...selected]" :clear="clear" />
          <UButton icon="i-lucide-download" color="neutral" variant="ghost" :loading="downloading" :aria-label="$t('lens.actions.download')" @click="download({ ids: [...selected] })"><span class="hidden xl:inline">{{ $t('lens.actions.download') }}</span></UButton>
          <UButton v-if="canRemove" icon="i-lucide-book-minus" color="neutral" variant="ghost" :aria-label="$t('lens.actions.removeFromAlbum')" @click="removeFromAlbum" />
          <template v-if="ownSelection">
            <UButton v-if="view === 'archive'" icon="i-lucide-archive-restore" color="neutral" variant="ghost" :aria-label="$t('lens.actions.unarchive')" @click="bulk('unarchive')" />
            <UButton v-else icon="i-lucide-archive" color="neutral" variant="ghost" :aria-label="$t('lens.actions.archive')" @click="bulk('archive')" />
            <UButton icon="i-lucide-trash-2" color="error" variant="ghost" :aria-label="$t('lens.actions.trash')" @click="bulk('trash')"><span class="hidden xl:inline">{{ $t('lens.actions.trash') }}</span></UButton>
          </template>
          <p v-else-if="!canRemove" class="text-xs text-(--ui-text-muted)">{{ $t('lens.shared.othersItems') }}</p>
        </template>
        </div>
      </div>
    </template>

    <div class="relative min-h-[60vh]" @dragover="onDragOver" @dragleave.self="dropping = false" @drop="onDrop">
      <div class="mb-6 flex flex-wrap items-end gap-3">
        <div class="min-w-0 flex-1">
          <h1 class="truncate font-title text-[34px] font-semibold leading-tight tracking-[-0.025em] text-(--ui-text-highlighted)"><slot name="title">{{ title }}</slot></h1>
          <p v-if="buckets && total" class="mt-1 text-[14.5px] text-(--ui-text-dimmed)">{{ meta }}</p>
        </div>
        <div v-if="$slots.actions" class="flex flex-wrap items-center gap-2"><slot name="actions" /></div>
      </div>
      <slot name="header" />
      <div v-if="dropping" class="pointer-events-none fixed inset-4 z-40 grid place-items-center rounded-2xl border-2 border-dashed border-(--ui-primary) bg-(--ui-bg)/80 backdrop-blur-sm lg:start-64">
        <p class="flex items-center gap-2 text-sm font-medium text-(--ui-primary)"><UIcon name="i-lucide-upload" class="size-5" />{{ $t('lens.upload.drop') }}</p>
      </div>
      <div v-if="view === 'trash' && purge?.deleting" class="mb-3 rounded-md bg-(--ui-bg-elevated) p-3 text-sm" role="status">
        <p class="mb-2">{{ $t('lens.trashDeleting', { remaining: purge.remaining, total: purge.total }) }}</p>
        <UProgress :model-value="purge.total ? purge.total - purge.remaining : 0" :max="purge.total || 1" size="sm" />
      </div>
      <p v-if="view === 'trash' && total" class="mb-2 text-xs text-(--ui-text-muted)">{{ $t('lens.trashNotice') }}</p>
      <div v-if="failed && !buckets" class="py-24 text-center">
        <UIcon name="i-lucide-cloud-off" class="mx-auto size-8 text-(--ui-text-dimmed)" />
        <p class="mt-3 text-sm text-(--ui-text-muted)">{{ $t('common.unavailable') }}</p>
        <UButton class="mt-4" color="neutral" variant="outline" icon="i-lucide-rotate-ccw" @click="load">{{ $t('common.retry') }}</UButton>
      </div>
      <div v-else-if="!buckets" class="flex justify-center py-24" role="status">
        <UIcon name="i-lucide-loader-circle" class="size-6 animate-spin text-(--ui-text-muted)" />
        <span class="sr-only">{{ $t('common.loading') }}</span>
      </div>
      <AppEmptyState v-else-if="!buckets.length && view === 'timeline'" app="lens" :title="empty.title" :body="empty.hint">
        <UButton v-if="canUpload" icon="i-lucide-upload" @click="fileInput?.click()">{{ $t('lens.actions.upload') }}</UButton>
      </AppEmptyState>
      <div v-else-if="!buckets.length" class="grid place-items-center py-24 text-center">
        <span class="grid size-16 place-items-center rounded-2xl bg-(--ui-bg-elevated)"><UIcon :name="empty.icon" class="size-7 text-(--ui-text-muted)" /></span>
        <p class="mt-4 font-medium text-(--ui-text-highlighted)">{{ empty.title }}</p>
        <p class="mt-1 max-w-sm text-sm text-(--ui-text-muted)">{{ empty.hint }}</p>
        <UButton v-if="canUpload" class="mt-5" icon="i-lucide-upload" @click="fileInput?.click()">{{ $t('lens.actions.upload') }}</UButton>
      </div>
      <LensTimeline
        v-else
        :buckets="buckets"
        :months="months"
        :selected="selected"
        :range="range"
        :date-field="view === 'trash' ? 'trashed_at' : 'taken_at'"
        @near="(list: string[]) => (near = new Set(list))"
        @need="(m: string, close?: boolean) => fetchMonth(m, close)"
        @open="(a: LensAsset) => (viewing = a)"
        @toggle="toggle"
        @toggle-many="toggleMany"
      />
    </div>

    <LensViewer
      v-if="viewing"
      :asset="viewing"
      :list="flat"
      :view="view"
      :album-id="albumId"
      @close="viewing = null"
      @navigate="(a: LensAsset) => (viewing = a)"
      @changed="lens.changed()"
      @add-to-album="(ids: string[]) => (picking = ids)"
      @near-end="nearEnd"
    />
    <LensAlbumPicker v-if="picking" :ids="picking" @close="picking = null" @done="picking = null; clear()" />
    <LensLocationDialog v-if="locating" :ids="locating" @close="locating = null" @saved="locating = null; clear(); lens.changed()" />

    <UModal :open="!!confirmDelete" :title="$t('lens.confirm.deleteTitle', { count: confirmDelete?.length || 0 })" :description="$t('lens.confirm.deleteBody')" @update:open="(v: boolean) => !v && (confirmDelete = null)">
      <template #footer>
        <div class="flex w-full justify-end gap-2">
          <UButton color="neutral" variant="ghost" @click="confirmDelete = null">{{ $t('common.cancel') }}</UButton>
          <UButton color="error" icon="i-lucide-trash" @click="deleteForever(confirmDelete!)">{{ $t('lens.actions.deleteForever') }}</UButton>
        </div>
      </template>
    </UModal>
    <UModal v-model:open="confirmEmpty" :title="$t('lens.confirm.emptyTitle')" :description="$t('lens.confirm.emptyBody', { count: total })">
      <template #footer>
        <div class="flex w-full justify-end gap-2">
          <UButton color="neutral" variant="ghost" @click="confirmEmpty = false">{{ $t('common.cancel') }}</UButton>
          <UButton color="error" icon="i-lucide-trash" @click="emptyTrash">{{ $t('lens.actions.emptyTrash') }}</UButton>
        </div>
      </template>
    </UModal>
    <!-- Kept outside the top bar: a selection replaces it, and the menus still open these pickers. -->
    <input ref="fileInput" type="file" multiple accept="image/*,video/*,.heic,.heif,.avi,.wmv,.asf,.vob,.mpg,.mpeg" class="hidden" :aria-label="$t('lens.actions.upload')" @change="onPick">
    <input ref="folderInput" type="file" multiple webkitdirectory class="hidden" :aria-label="$t('lens.actions.uploadFolder')" @change="onPick">
  </LensFrame>
</template>
