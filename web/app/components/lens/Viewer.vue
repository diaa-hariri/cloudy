<script setup lang="ts">
import { intlLocale } from '~~/i18n/plurals'
import { isProblem } from '~/utils/problem'
import type { LensAsset, LensAssetDetail, LensStack, LensView } from '~/utils/types'

// Full-screen viewer. Photos show the 1920 px preview (the original on zoom); videos stream the
// original, or the converted copy when the browser cannot play the original, with Range requests. Arrow keys and swipes move through the loaded timeline, `i` toggles
// the details, Escape closes.
// `highlightText`: an OCR search's words, outlined where the photo shows them.
const props = defineProps<{ asset: LensAsset; list: LensAsset[]; view: LensView; albumId?: string | null; highlightText?: string }>()
const emit = defineEmits<{ close: []; navigate: [asset: LensAsset]; changed: []; addToAlbum: [ids: string[]]; nearEnd: [] }>()
const lens = useLens()
const f = useFormat()
const toast = useToast()
const errorText = useErrorText()
const { t, locale } = useI18n()

const detail = ref<LensAssetDetail | null>(null)
const detailLoaded = ref(false)
// The details panel: closed whenever the viewer opens, kept while moving between items (this component lives from
// opening to closing, however it is closed).
const info = ref(false)
// An answer that arrives after moving on belongs to another item and is not shown on this one.
const isCurrent = (id: string) => id === props.asset.id
function show(d: LensAssetDetail) {
  if (isCurrent(d.id)) detail.value = d
}
const zoom = ref(false)
const failed = ref(false)
// A stack member shown from the stack strip is not in the list itself: it stands at its cover's place.
const index = computed(() => {
  const i = props.list.findIndex((a) => a.id === props.asset.id)
  const cover = props.asset.stack?.cover
  return i >= 0 || !cover ? i : props.list.findIndex((a) => a.id === cover)
})
const current = computed<LensAsset>(() => detail.value ?? props.asset)

// Live Photos: the motion part plays over the photo (its converted copy when the browser needs one).
const live = ref<string | null>(null)
watch(
  () => props.asset.id,
  async (id) => {
    zoom.value = false
    failed.value = false
    live.value = null
    detail.value = null
    detailLoaded.value = false
    try {
      show(await lens.asset(id))
    } catch {
      // the summary is enough to show the picture
    }
    if (id === props.asset.id) detailLoaded.value = true
    // Warm the neighbours so stepping through is instant.
    for (const n of [props.list[index.value + 1], props.list[index.value - 1]]) if (n?.preview) new Image().src = n.preview
    if (index.value >= props.list.length - 3) emit('nearEnd')
  },
  { immediate: true },
)

function step(by: number) {
  const next = props.list[index.value + by]
  if (next) emit('navigate', next)
}
function onKey(e: KeyboardEvent) {
  if ((e.target as HTMLElement)?.closest('input, textarea, video')) return
  // A menu, list or dialog open over the viewer (its "More" menu, the share-link dialog) takes the keys:
  // Escape closes that one only.
  if (e.defaultPrevented || document.querySelector('[role=menu], [role=listbox]') || document.querySelectorAll('[role=dialog]').length > 1) return
  const rtl = document.documentElement.dir === 'rtl'
  if (e.key === 'Escape') (zoom.value ? (zoom.value = false) : emit('close'))
  else if (e.key === 'ArrowRight') step(rtl ? -1 : 1)
  else if (e.key === 'ArrowLeft') step(rtl ? 1 : -1)
  else if (e.key === 'i') info.value = !info.value
  else if (e.key === 'f' && editable.value && mine.value) toggleFavorite()
  else if (e.key === 'Delete' && editable.value && mine.value) act('trash')
}
useLensViewerOpen()
// Browser Back closes the viewer (as in Immich): opening adds one history entry at the same address; Back
// lands on the gallery's entry and closes the viewer; closing it otherwise removes that entry again. When the
// viewer closes because another page opened, history is left as it is.
let ownEntry = false
function onPop() {
  if (ownEntry && !(history.state as { lensViewer?: boolean } | null)?.lensViewer) {
    ownEntry = false
    emit('close')
  }
}
onMounted(() => {
  history.pushState({ ...(history.state as object | null), lensViewer: true }, '')
  ownEntry = true
  window.addEventListener('popstate', onPop)
})
onBeforeUnmount(() => {
  window.removeEventListener('popstate', onPop)
  if (ownEntry && (history.state as { lensViewer?: boolean } | null)?.lensViewer) history.back()
})
onMounted(() => window.addEventListener('keydown', onKey))
onBeforeUnmount(() => window.removeEventListener('keydown', onKey))

let touchX: number | null = null
function onTouchStart(e: TouchEvent) {
  touchX = e.touches.length === 1 && !zoom.value ? e.touches[0]!.clientX : null
}
function onTouchEnd(e: TouchEvent) {
  if (touchX === null) return
  const dx = e.changedTouches[0]!.clientX - touchX
  const rtl = document.documentElement.dir === 'rtl'
  if (Math.abs(dx) > 60) step((dx < 0) !== rtl ? 1 : -1)
  touchX = null
}

const mine = computed(() => current.value.mine !== false)
// Trash and locked-folder items are not edited in place (restore, or move out of the folder, first).
const editable = computed(() => props.view !== 'trash' && props.view !== 'locked')

// Stacks: the members under the picture, to look through, choose the cover, take one out, or unstack.
const stack = ref<LensStack | null>(null)
const stackOpen = useCookie<boolean>('cloudy_lens_stack', { default: () => true, sameSite: 'strict' })
async function loadStack() {
  const id = (detail.value ?? props.asset).stack?.id
  if (!id || !mine.value || !editable.value) return void (stack.value = null)
  if (stack.value?.id === id && stack.value.items.some((a) => a.id === props.asset.id)) return
  const wanted = () => (detail.value ?? props.asset).stack?.id === id
  try {
    const s = await lens.stack(id)
    if (wanted()) stack.value = s
  } catch {
    if (wanted()) stack.value = null
  }
}
watch(() => [props.asset.id, detail.value?.stack?.id], loadStack, { immediate: true })
async function stackAction(action: 'cover' | 'remove' | 'unstack') {
  const s = stack.value
  if (!s) return
  try {
    if (action === 'cover') stack.value = await lens.setStackCover(s.id, current.value.id)
    else if (action === 'remove') {
      stack.value = (await lens.removeFromStack(s.id, [current.value.id])).stack
      // The photo is back in the timeline; the viewer goes on with the stack (its main photo).
      const main = stack.value?.items.find((a) => a.id === stack.value!.cover)
      if (main) {
        toast.add({ title: t('lens.stack.done.remove'), color: 'success' })
        emit('changed')
        emit('navigate', main)
        return
      }
    } else {
      // Unstacking changes only the grouping (files, albums, favourites, faces and descriptions stay):
      // the toast can stack the same items again under the same main photo.
      // The confirmation and its Undo stay in the viewer (a toast under the viewer is out of reach for
      // keyboard and screen reader users while it is open).
      await lens.unstack(s.id)
      stack.value = null
      unstacked.value = { ids: s.items.map((a) => a.id), cover: s.cover }
      show(await lens.asset(current.value.id))
      emit('changed')
      return
    }
    toast.add({ title: t(`lens.stack.done.${action}`), color: 'success' })
    show(await lens.asset(current.value.id))
    emit('changed')
  } catch (e) {
    toast.add({ title: errorText(e), color: 'error' })
  }
}
// After "Unstack": the confirmation, with Undo (stacks the same items under the same main photo again).
const unstacked = ref<{ ids: string[]; cover: string } | null>(null)
watch(() => props.asset.id, () => (unstacked.value = null))
async function restack() {
  const u = unstacked.value
  if (!u) return
  unstacked.value = null
  try {
    await lens.createStack(u.ids, u.cover)
    show(await lens.asset(current.value.id))
    await loadStack()
    emit('changed')
  } catch (e) {
    toast.add({ title: errorText(e), color: 'error' })
  }
}
// The stack's actions, in the strip and in the "More" menu.
const stackItems = computed(() =>
  stack.value && stack.value.items.length > 1
    ? [
        ...(stack.value.cover !== current.value.id ? [{ label: t('lens.stack.makeCover'), icon: 'i-lucide-star', onSelect: () => stackAction('cover') }] : []),
        { label: t('lens.stack.remove'), icon: 'i-lucide-square-minus', onSelect: () => stackAction('remove') },
        { label: t('lens.stack.unstack'), icon: 'i-lucide-ungroup', onSelect: () => stackAction('unstack') },
      ]
    : [],
)
const linking = ref(false)

// Faces outlined on the photo while their name is hovered in the details.
const imgEl = ref<HTMLImageElement>()
// Where the picture is drawn (layout sizes are not reactive: kept up to date by an observer).
const imgBox = ref<{ left: number; top: number; width: number; height: number } | null>(null)
function measureImg() {
  const img = imgEl.value
  imgBox.value = img && img.offsetWidth ? { left: img.offsetLeft, top: img.offsetTop, width: img.offsetWidth, height: img.offsetHeight } : null
}
let imgObserver: ResizeObserver | null = null
onMounted(() => {
  imgObserver = new ResizeObserver(measureImg)
  watch(imgEl, (now, before) => {
    if (before) imgObserver?.unobserve(before)
    if (now) imgObserver?.observe(now)
    measureImg()
  }, { immediate: true, flush: 'post' })
})
onBeforeUnmount(() => imgObserver?.disconnect())
const highlight = ref<[number, number, number, number] | null>(null)
const outline = computed(() => {
  const r = imgBox.value
  const b = highlight.value
  if (!r || !b || zoom.value) return null
  return {
    left: `${r.left + b[0] * r.width}px`,
    top: `${r.top + b[1] * r.height}px`,
    width: `${(b[2] - b[0]) * r.width}px`,
    height: `${(b[3] - b[1]) * r.height}px`,
  }
})
watch(() => props.asset.id, () => {
  highlight.value = null
  drawing.value = false
  undoNote.value = null
})

// Drawing a face the detector missed, then saying who it is (with undo).
const drawing = ref(false)
const drawn = ref<[number, number, number, number] | null>(null)
const peopleRevision = ref(0)
const offerUndo = useFaceUndo()
// The last face change of this photo, with Undo inside the dialog (toasts lie outside it, where assistive
// technology cannot reach while the viewer is open).
const undoNote = ref<{ title: string; token: string } | null>(null)
function noteUndo(title: string, token: string, assetId: string) {
  if (isCurrent(assetId)) undoNote.value = { title, token }
  offerUndo(title, token, () => {
    undoNote.value = null
    peopleRevision.value++
  })
}
async function undoInline() {
  const note = undoNote.value
  undoNote.value = null
  if (!note) return
  try {
    await lens.undoFaces(note.token)
    toast.add({ title: t('lens.faces.undone'), color: 'neutral' })
    peopleRevision.value++
    lens.changed()
  } catch (e) {
    toast.add({ title: errorText(e), color: 'error' })
  }
}
// Text in the photo (OCR): the lines matching the search are outlined on the picture.
const fold = (s: string) => s.normalize('NFD').replace(/[\u0300-\u036f\u064b-\u065f\u0670\u0640]/g, '').toLowerCase()
const textBoxes = computed(() => {
  const r = imgBox.value
  const lines = detail.value?.text?.lines ?? []
  const words = fold(props.highlightText ?? '').replace(/"/g, '').split(/\s+/).filter(Boolean)
  if (!r || zoom.value || !words.length || !lines.length) return []
  return lines
    .filter((l) => words.some((w) => fold(l.text).includes(w)))
    .map((l) => {
      const xs = [l.box[0]!, l.box[2]!, l.box[4]!, l.box[6]!]
      const ys = [l.box[1]!, l.box[3]!, l.box[5]!, l.box[7]!]
      return {
        left: `${r.left + Math.min(...xs) * r.width}px`,
        top: `${r.top + Math.min(...ys) * r.height}px`,
        width: `${(Math.max(...xs) - Math.min(...xs)) * r.width}px`,
        height: `${(Math.max(...ys) - Math.min(...ys)) * r.height}px`,
      }
    })
})
// Opened from a search of text in photos: the lines read are shown at once.
const showText = ref(!!props.highlightText)
watch(() => props.asset.id, () => (showText.value = !!props.highlightText))
// Description: written by the owner, saved when the field loses focus.
const description = ref('')
watch(detail, (d) => (description.value = d?.description ?? ''), { immediate: true })
async function saveDescription() {
  const d = detail.value
  if (!d || (d.description ?? '') === description.value.trim()) return
  try {
    show(await lens.update(d.id, { description: description.value.trim() || null }))
    emit('changed')
  } catch (e) {
    toast.add({ title: errorText(e), color: 'error' })
  }
}
const frame = computed(() => {
  const img = imgEl.value
  if (!img || zoom.value) return null
  return { left: `${img.offsetLeft}px`, top: `${img.offsetTop}px`, width: `${img.offsetWidth}px`, height: `${img.offsetHeight}px` }
})
function startDrawing() {
  zoom.value = false
  drawing.value = true
}
async function addFace(target: { person?: string; name?: string }) {
  const box = drawn.value
  drawn.value = null
  if (!box) return
  const assetId = current.value.id
  try {
    const answer = await lens.addFace(assetId, box, target.person ? { person: target.person } : { name: target.name ?? null })
    peopleRevision.value++
    lens.changed()
    noteUndo(t('lens.faces.added', { name: answer.face.person?.name || t('lens.people.unnamed') }), answer.undo, assetId)
  } catch (e) {
    toast.add({ title: errorText(e), color: 'error' })
  }
}

// Location in Cloudy: corrected, hidden or restored without touching the file.
const locating = ref(false)
async function setLocation(mode: 'remove' | 'reset') {
  try {
    await lens.setLocation([current.value.id], { mode })
    toast.add({ title: mode === 'remove' ? t('lens.location.hidden') : t('lens.location.restored'), color: 'success' })
    show(await lens.asset(current.value.id))
    emit('changed')
  } catch (e) {
    toast.add({ title: errorText(e), color: 'error' })
  }
}
async function onLocated() {
  locating.value = false
  show(await lens.asset(current.value.id))
  emit('changed')
}

async function playLive() {
  const id = detail.value?.live_video
  if (!id) return
  const assetId = props.asset.id
  try {
    const motion = await lens.asset(id)
    if (isCurrent(assetId)) live.value = motion.play ?? lens.originalUrl(id)
  } catch (e) {
    toast.add({ title: errorText(e), color: 'error' })
  }
}

const videoSrc = computed(() => (detailLoaded.value ? (detail.value?.play ?? lens.originalUrl(current.value.id)) : null))
const preparing = computed(() => ['pending', 'processing'].includes(detail.value?.playback ?? ''))

const photoSrc = computed(() => {
  if (zoom.value || (!current.value.preview && current.value.processing === 'failed')) return lens.originalUrl(current.value.id)
  return current.value.preview ?? current.value.thumb
})

async function toggleFavorite() {
  try {
    show(await lens.update(current.value.id, { favorite: !current.value.favorite }))
    emit('changed')
  } catch (e) {
    toast.add({ title: errorText(e), color: 'error' })
  }
}
// Actions that take the item out of this view move on to the next one.
async function act(action: 'archive' | 'unarchive' | 'trash' | 'restore' | 'delete') {
  try {
    if (action === 'delete' && props.view === 'locked') await lens.deleteLocked([current.value.id])
    else await lens.bulk([current.value.id], action)
    const id = current.value.id
    const undo = ({ trash: 'restore', archive: 'unarchive' } as const)[action as 'trash' | 'archive']
    toast.add({
      title: t(`lens.done.${action}`, { count: 1 }),
      color: 'success',
      ...(undo
        ? { actions: [{ label: t('common.undo'), icon: 'i-lucide-undo-2', color: 'neutral' as const, variant: 'outline' as const, onClick: async () => {
            try {
              await lens.bulk([id], undo)
              toast.add({ title: t(`lens.done.${undo}`, { count: 1 }), color: 'success' })
              emit('changed')
            } catch (e) {
              toast.add({ title: errorText(e), color: 'error' })
            }
          } }] }
        : {}),
    })
    const next = props.list[index.value + 1] ?? props.list[index.value - 1]
    emit('changed')
    if (next) emit('navigate', next)
    else emit('close')
  } catch (e) {
    toast.add({ title: errorText(e), color: 'error' })
  }
}
async function moveLocked(into: boolean) {
  try {
    await lens.moveLocked([current.value.id], into)
    toast.add({ title: t(into ? 'lens.locked.movedIn' : 'lens.locked.movedOut', { count: 1 }), color: 'success', icon: into ? 'i-lucide-lock' : 'i-lucide-lock-open' })
    const next = props.list[index.value + 1] ?? props.list[index.value - 1]
    emit('changed')
    if (next) emit('navigate', next)
    else emit('close')
  } catch (e) {
    const code = isProblem(e) ? e.code : null
    toast.add({ title: code === 'locked_folder_not_set_up' ? t('lens.locked.setUpFirst') : errorText(e), color: code === 'locked_folder_not_set_up' ? 'neutral' : 'error' })
  }
}
async function removeFromAlbum() {
  if (!props.albumId) return
  try {
    await lens.removeFromAlbum(props.albumId, [current.value.id])
    toast.add({ title: t('lens.done.removed', { count: 1 }), color: 'success' })
    const next = props.list[index.value + 1] ?? props.list[index.value - 1]
    emit('changed')
    if (next) emit('navigate', next)
    else emit('close')
  } catch (e) {
    toast.add({ title: errorText(e), color: 'error' })
  }
}
function download() {
  const a = document.createElement('a')
  a.href = lens.originalUrl(current.value.id, true)
  a.rel = 'noopener'
  document.body.appendChild(a)
  a.click()
  a.remove()
}

const when = computed(() =>
  new Intl.DateTimeFormat(intlLocale(locale.value), { dateStyle: 'full', timeStyle: 'short' }).format(new Date(current.value.taken_at)),
)
const megapixels = computed(() => (current.value.width && current.value.height ? ((current.value.width * current.value.height) / 1e6).toFixed(1) : null))
const camera = computed(() => [detail.value?.metadata.camera_make, detail.value?.metadata.camera_model].filter(Boolean).join(' '))
const placeName = usePlaceName()
const placeLabel = computed(() => placeName(detail.value?.metadata.place))
const place = computed(() => {
  const m = detail.value?.metadata
  if (m?.latitude == null || m.longitude == null) return null
  const fmt = (v: number, pos: string, neg: string) => `${Math.abs(v).toFixed(4)}° ${v >= 0 ? pos : neg}`
  return `${fmt(m.latitude, 'N', 'S')}, ${fmt(m.longitude, 'E', 'W')}`
})
const duration = (s: number) => `${Math.floor(s / 60)}:${String(Math.round(s % 60)).padStart(2, '0')}`
// Design 12: controls are 40 px rounded squares on a light veil; the title names the day, the time and the place.
const light = 'size-10 justify-center rounded-control bg-white/10 text-white hover:bg-white/20'
const dayTitle = computed(() => {
  const d = new Date(current.value.taken_at.includes('T') ? current.value.taken_at : current.value.taken_at.replace(' ', 'T'))
  const start = (x: Date) => new Date(x.getFullYear(), x.getMonth(), x.getDate()).getTime()
  const diff = Math.round((start(new Date()) - start(d)) / 86400000)
  if (diff === 0) return t('lens.day.today')
  if (diff === 1) return t('lens.day.yesterday')
  return new Intl.DateTimeFormat(intlLocale(locale.value), { day: 'numeric', month: 'long', year: 'numeric' }).format(d)
})
const subtitle = computed(() => {
  const d = new Date(current.value.taken_at.includes('T') ? current.value.taken_at : current.value.taken_at.replace(' ', 'T'))
  const time = new Intl.DateTimeFormat(intlLocale(locale.value), { hour: '2-digit', minute: '2-digit' }).format(d)
  const where = placeLabel.value || current.value.place
  return where ? `${time} · ${where}` : time
})
// The filmstrip (design 12): up to nine neighbours around the current item.
const strip = computed(() => {
  const i = index.value
  if (i < 0 || props.list.length < 2) return []
  const from = Math.max(0, Math.min(i - 4, props.list.length - 9))
  return props.list.slice(from, from + 9)
})
</script>

<template>
  <UModal :open="true" fullscreen :close="false" :title="current.filename" :ui="{ content: 'bg-stratus-950 text-white', header: 'hidden', body: 'p-0 sm:p-0 flex h-full' }" @update:open="(v: boolean) => !v && emit('close')">
    <template #body>
      <div class="flex min-w-0 flex-1 flex-col">
        <header class="flex items-center gap-2 px-3 py-3 sm:px-4">
          <UButton icon="i-lucide-x" color="neutral" variant="ghost" :class="light" :aria-label="$t('common.close')" @click="emit('close')" />
          <div class="min-w-0 flex-1 px-2">
            <p class="truncate text-[15px] font-semibold">{{ dayTitle }}</p>
            <p class="truncate text-xs text-white/60">{{ subtitle }}</p>
          </div>
          <UButton
            v-if="current.live && detail?.live_video"
            icon="i-lucide-circle-play"
            color="neutral"
            variant="ghost"
            :class="[light, live ? 'bg-white/15' : '']"
            :aria-pressed="!!live"
            @click="live ? (live = null) : playLive()"
          >
            <span class="text-xs font-semibold tracking-wide">{{ $t('lens.viewer.live') }}</span>
          </UButton>
          <template v-if="editable && mine">
            <UButton color="neutral" variant="ghost" square :class="[light, current.favorite ? 'bg-rose-500/20 text-rose-400 hover:bg-rose-500/30' : '']" :aria-label="current.favorite ? $t('lens.actions.unfavorite') : $t('lens.actions.favorite')" :aria-pressed="current.favorite" @click="toggleFavorite"><LensHeart :filled="current.favorite" class="size-5" /></UButton>
            <UButton icon="i-lucide-book-plus" color="neutral" variant="ghost" :class="light" class="hidden sm:inline-flex" :aria-label="$t('lens.actions.addToAlbum')" @click="emit('addToAlbum', [current.id])" />
          </template>
          <UButton v-if="current.kind === 'photo'" :icon="zoom ? 'i-lucide-zoom-out' : 'i-lucide-zoom-in'" color="neutral" variant="ghost" :class="light" class="hidden sm:inline-flex" :aria-label="zoom ? $t('lens.viewer.fit') : $t('lens.viewer.original')" :aria-pressed="zoom" @click="zoom = !zoom" />
          <UButton icon="i-lucide-info" color="neutral" variant="ghost" :class="[light, info ? 'bg-white/25' : '']" :aria-label="$t('lens.viewer.info')" :aria-pressed="info" @click="info = !info" />
          <UDropdownMenu
            :items="[
              [{ label: $t('lens.actions.download'), icon: 'i-lucide-download', onSelect: download }, ...(mine && editable ? [{ label: $t('shareLinks.shareLink'), icon: 'i-lucide-link', onSelect: () => (linking = true) }] : [])],
              !mine
                ? []
                : view === 'trash'
                ? [{ label: $t('lens.actions.restore'), icon: 'i-lucide-undo-2', onSelect: () => act('restore') }, { label: $t('lens.actions.deleteForever'), icon: 'i-lucide-trash', color: 'error', onSelect: () => act('delete') }]
                : view === 'locked'
                ? [{ label: $t('lens.locked.moveOut'), icon: 'i-lucide-lock-open', onSelect: () => moveLocked(false) }, { label: $t('lens.actions.deleteForever'), icon: 'i-lucide-trash', color: 'error', onSelect: () => act('delete') }]
                : [
                    { label: $t('lens.actions.addToAlbum'), icon: 'i-lucide-book-plus', onSelect: () => emit('addToAlbum', [current.id]) },
                    ...(albumId ? [{ label: $t('lens.actions.removeFromAlbum'), icon: 'i-lucide-book-minus', onSelect: removeFromAlbum }] : []),
                    current.archived
                      ? { label: $t('lens.actions.unarchive'), icon: 'i-lucide-archive-restore', onSelect: () => act('unarchive') }
                      : { label: $t('lens.actions.archive'), icon: 'i-lucide-archive', onSelect: () => act('archive') },
                    { label: $t('lens.locked.moveIn'), icon: 'i-lucide-lock', onSelect: () => moveLocked(true) },
                    { label: $t('lens.actions.trash'), icon: 'i-lucide-trash-2', onSelect: () => act('trash') },
                  ],
              stackItems,
            ]"
            :content="{ align: 'end' }"
          >
            <UButton icon="i-lucide-ellipsis" color="neutral" variant="ghost" :class="light" :aria-label="$t('lens.viewer.more')" />
          </UDropdownMenu>
        </header>

        <div
          class="relative flex min-h-0 flex-1 items-center justify-center"
          :class="zoom ? 'overflow-auto' : 'overflow-hidden px-2 pb-2 sm:px-20 sm:pb-3'"
          @touchstart.passive="onTouchStart"
          @touchend="onTouchEnd"
        >
          <UButton v-if="index > 0 && !zoom" icon="i-lucide-chevron-left" size="xl" color="neutral" variant="ghost" class="absolute start-3 z-10 hidden size-11 justify-center rounded-full bg-white/10 text-white hover:bg-white/20 sm:inline-flex rtl:rotate-180" :aria-label="$t('lens.viewer.previous')" @click="step(-1)" />
          <UButton v-if="index >= 0 && index < list.length - 1 && !zoom" icon="i-lucide-chevron-right" size="xl" color="neutral" variant="ghost" class="absolute end-3 z-10 hidden size-11 justify-center rounded-full bg-white/10 text-white hover:bg-white/20 sm:inline-flex rtl:rotate-180" :aria-label="$t('lens.viewer.next')" @click="step(1)" />

          <video
            v-if="current.kind === 'video' && videoSrc && !failed"
            :key="videoSrc"
            :src="videoSrc"
            :poster="current.preview || undefined"
            controls
            autoplay
            playsinline
            class="max-h-full max-w-full"
            @error="failed = true"
          />
          <video
            v-else-if="live"
            :key="live"
            :src="live"
            autoplay
            playsinline
            class="max-h-full max-w-full"
            :aria-label="$t('lens.viewer.live')"
            @ended="live = null"
            @error="live = null"
          />
          <template v-else-if="photoSrc && !failed">
            <img
              ref="imgEl"
              :key="`${current.id}:${zoom}`"
              :src="photoSrc"
              :alt="current.filename"
              class="select-none"
              :class="zoom ? 'max-w-none cursor-zoom-out' : 'max-h-full max-w-full cursor-zoom-in object-contain sm:rounded-2xl'"
              draggable="false"
              @dblclick="zoom = !zoom"
              @load="measureImg"
              @error="failed = true"
            >
            <LensFaceDraw v-if="drawing && frame" :frame="frame" @cancel="drawing = false" @done="(b) => { drawing = false; drawn = b }" />
            <span v-if="outline && !drawing" class="pointer-events-none absolute rounded-lg shadow-[0_0_0_9999px_rgb(0_0_0/0.35)] ring-2 ring-white transition-all duration-150" :style="outline" />
            <span v-for="(b, i) in textBoxes" :key="`t${i}`" class="pointer-events-none absolute rounded-sm bg-amber-300/25 ring-2 ring-amber-300" :style="b" aria-hidden="true" />
          </template>
          <div v-else-if="failed || current.processing === 'failed'" class="max-w-sm text-center text-sm text-white/70" role="status">
            <UIcon :name="current.kind === 'video' ? 'i-lucide-film' : 'i-lucide-image-off'" class="mx-auto size-8" />
            <p class="mt-3">
              {{ current.kind !== 'video' ? $t('lens.viewer.noPreview') : preparing ? $t('lens.viewer.videoPreparing') : $t('lens.viewer.videoUnsupported') }}
            </p>
            <UButton class="mt-4" icon="i-lucide-download" color="neutral" variant="outline" @click="download">{{ $t('lens.actions.download') }}</UButton>
          </div>
          <div v-else class="text-center text-sm text-white/70" role="status">
            <UIcon name="i-lucide-loader-circle" class="mx-auto size-6 animate-spin" />
            <p class="mt-3">{{ $t('lens.viewer.processing') }}</p>
          </div>
        </div>
        <nav v-if="strip.length > 1 && !zoom && !(stack && stack.items.length > 1)" class="hidden justify-center gap-2 px-4 pb-4 sm:flex" :aria-label="$t('lens.viewer.strip')">
          <button
            v-for="a in strip"
            :key="a.id"
            type="button"
            class="size-11 shrink-0 overflow-hidden rounded-[10px] bg-white/10 outline-none transition-opacity focus-visible:ring-2 focus-visible:ring-white"
            :class="a.id === current.id || a.id === asset.id ? 'opacity-100 ring-2 ring-white' : 'opacity-55 hover:opacity-100'"
            :aria-label="a.filename"
            :aria-current="a.id === current.id || a.id === asset.id ? 'true' : undefined"
            @click="emit('navigate', a)"
          >
            <img v-if="a.thumb" :src="a.thumb" alt="" loading="lazy" class="size-full object-cover">
          </button>
        </nav>
        <div v-if="unstacked" role="status" class="flex items-center gap-3 border-t border-white/10 px-3 py-2.5 text-sm sm:px-4">
          <UIcon name="i-lucide-ungroup" class="size-4 shrink-0 text-white/70" />
          <span class="min-w-0 flex-1 text-white/90">{{ $t('lens.stack.done.unstack') }}</span>
          <UButton size="xs" color="neutral" variant="ghost" icon="i-lucide-undo-2" class="bg-white/10 text-white ring-1 ring-white/30 ring-inset hover:bg-white/20" @click="restack">{{ $t('lens.faces.undo') }}</UButton>
        </div>
        <section v-if="stack && stack.items.length > 1" class="border-t border-white/10 px-2 pb-2 pt-1.5 sm:px-3" :aria-label="$t('lens.stack.title', { count: stack.count })">
          <div class="flex items-center gap-1">
            <UButton size="xs" color="neutral" variant="ghost" class="text-white hover:bg-white/10" :icon="stackOpen ? 'i-lucide-chevron-down' : 'i-lucide-chevron-up'" :aria-expanded="stackOpen" @click="stackOpen = !stackOpen">
              <UIcon name="i-lucide-layers" class="size-3.5" />{{ $t('lens.stack.title', { count: stack.count }) }}
            </UButton>
            <!-- The stack's actions, named (wide screens) or in a menu (phones). -->
            <div class="ms-auto hidden items-center gap-1 sm:flex">
              <UButton v-for="a in stackItems" :key="a.label" size="xs" color="neutral" variant="ghost" :icon="a.icon" class="text-white hover:bg-white/10" @click="a.onSelect">{{ a.label }}</UButton>
            </div>
            <UDropdownMenu :items="stackItems" :content="{ align: 'end' }">
              <UButton size="xs" color="neutral" variant="ghost" icon="i-lucide-ellipsis" class="ms-auto text-white hover:bg-white/10 sm:hidden" :aria-label="$t('lens.stack.actions')" />
            </UDropdownMenu>
          </div>
          <ul v-if="stackOpen" class="mt-1 flex gap-1.5 overflow-x-auto pb-1">
            <li v-for="a in stack.items" :key="a.id" class="shrink-0">
              <button
                type="button"
                class="relative block size-14 overflow-hidden rounded-md ring-2 outline-none focus-visible:ring-white sm:size-16"
                :class="a.id === current.id ? 'ring-(--ui-primary)' : 'ring-transparent opacity-70 hover:opacity-100'"
                :aria-current="a.id === current.id ? 'true' : undefined"
                :aria-label="a.filename + (a.id === stack.cover ? ` (${$t('lens.stack.cover')})` : '')"
                @click="emit('navigate', a)"
              >
                <img v-if="a.thumb" :src="a.thumb" alt="" loading="lazy" class="size-full object-cover">
                <span v-if="a.id === stack.cover" class="absolute inset-x-0 bottom-0 flex items-center justify-center gap-0.5 bg-black/60 py-0.5 text-[10px] font-semibold text-white" aria-hidden="true"><UIcon name="i-lucide-star" class="size-2.5 fill-white" />{{ $t('lens.stack.primary') }}</span>
              </button>
            </li>
          </ul>
        </section>
      </div>

      <aside
        v-if="info"
        class="absolute inset-x-0 bottom-0 z-20 max-h-[55%] overflow-y-auto rounded-t-2xl bg-(--ui-bg) p-5 text-(--ui-text) shadow-2xl sm:static sm:max-h-none sm:w-80 sm:shrink-0 sm:rounded-none sm:border-s sm:border-white/10"
        :aria-label="$t('lens.viewer.info')"
      >
        <div class="flex items-center justify-between">
          <h2 class="text-sm font-semibold text-(--ui-text-highlighted)">{{ $t('lens.viewer.info') }}</h2>
          <UButton icon="i-lucide-x" size="xs" color="neutral" variant="ghost" :aria-label="$t('common.close')" @click="info = false" />
        </div>
        <dl class="mt-4 space-y-4 text-sm">
          <div v-if="detail?.owner_name" class="flex gap-3">
            <UIcon name="i-lucide-user" class="mt-0.5 size-4 shrink-0 text-(--ui-text-muted)" />
            <div>
              <dt class="text-xs text-(--ui-text-muted)">{{ $t('lens.shared.sharedBy') }}</dt>
              <dd class="text-(--ui-text-highlighted)">{{ detail.owner_name }}</dd>
            </div>
          </div>
          <div class="flex gap-3">
            <UIcon name="i-lucide-calendar" class="mt-0.5 size-4 shrink-0 text-(--ui-text-muted)" />
            <div>
              <dt class="sr-only">{{ $t('lens.info.taken') }}</dt>
              <dd class="text-(--ui-text-highlighted)">{{ when }}</dd>
              <dd class="text-xs text-(--ui-text-muted)">
                {{ detail?.metadata.date_source === 'metadata' ? $t('lens.info.fromCamera') : detail?.metadata.date_source === 'file' ? $t('lens.info.fromFile') : $t('lens.info.fromUpload') }}
                <template v-if="detail?.metadata.taken_offset"> · UTC{{ detail.metadata.taken_offset }}</template>
              </dd>
            </div>
          </div>
          <div v-if="detail && mine && view !== 'trash'" class="flex gap-3">
            <UIcon name="i-lucide-text" class="mt-2 size-4 shrink-0 text-(--ui-text-muted)" />
            <UTextarea v-model="description" :rows="1" autoresize :maxlength="2000" class="w-full" variant="ghost" :placeholder="$t('lens.info.addDescription')" :aria-label="$t('lens.info.description')" @blur="saveDescription" />
          </div>
          <div v-else-if="detail?.description" class="flex gap-3">
            <UIcon name="i-lucide-text" class="mt-0.5 size-4 shrink-0 text-(--ui-text-muted)" />
            <p class="whitespace-pre-line">{{ detail.description }}</p>
          </div>
          <div class="flex gap-3">
            <UIcon :name="current.kind === 'video' ? 'i-lucide-film' : 'i-lucide-image'" class="mt-0.5 size-4 shrink-0 text-(--ui-text-muted)" />
            <div class="min-w-0">
              <dt class="sr-only">{{ $t('lens.info.file') }}</dt>
              <dd class="break-words text-(--ui-text-highlighted)">{{ current.filename }}</dd>
              <dd class="text-xs text-(--ui-text-muted)">
                <template v-if="megapixels">{{ megapixels }} MP · {{ current.width }} × {{ current.height }} · </template>
                <template v-if="current.kind === 'video' && current.duration">{{ duration(current.duration) }} · </template>{{ f.bytes(current.size) }}
              </dd>
            </div>
          </div>
          <LensVideoSource v-if="detail && mine && current.kind === 'video' && view !== 'trash' && view !== 'locked'" :asset="current.id" :source="detail.video_source ?? null" />
          <div v-if="camera" class="flex gap-3">
            <UIcon name="i-lucide-camera" class="mt-0.5 size-4 shrink-0 text-(--ui-text-muted)" />
            <div>
              <dt class="sr-only">{{ $t('lens.info.camera') }}</dt>
              <dd class="text-(--ui-text-highlighted)">{{ camera }}</dd>
              <dd v-if="detail?.metadata.lens_model" class="text-xs text-(--ui-text-muted)">{{ detail.metadata.lens_model }}</dd>
            </div>
          </div>
          <LensViewerPeople
            v-if="detail && mine"
            :asset-id="current.id"
            :editable="mine && view !== 'trash'"
            :can-draw="mine && view !== 'trash' && current.kind === 'photo' && !!photoSrc && !failed"
            :revision="peopleRevision"
            @highlight="(b) => (highlight = b)"
            @navigate="emit('close')"
            @draw="startDrawing"
            @undoable="noteUndo"
          />
          <div v-if="undoNote" class="flex items-center gap-2 ps-7 text-xs text-(--ui-text-muted)" role="status">
            <span class="min-w-0 truncate">{{ undoNote.title }}</span>
            <UButton size="xs" color="neutral" variant="link" icon="i-lucide-undo-2" @click="undoInline">{{ $t('lens.faces.undo') }}</UButton>
          </div>
          <LensPersonPicker v-if="drawn" :title="$t('lens.people.whoIsThis')" @close="drawn = null" @pick="addFace" />
          <div v-if="place || (detail && mine && view !== 'trash')" class="flex gap-3">
            <UIcon name="i-lucide-map-pin" class="mt-0.5 size-4 shrink-0 text-(--ui-text-muted)" />
            <div class="min-w-0 flex-1">
              <dt class="sr-only">{{ $t('lens.info.location') }}</dt>
              <template v-if="place">
                <dd v-if="placeLabel" class="text-(--ui-text-highlighted)">
                  <NuxtLink :to="{ path: '/lens/places', query: { country: detail!.metadata.place!.country, place: detail!.metadata.place!.key ?? detail!.metadata.place!.name } }" class="hover:underline" @click="emit('close')">{{ placeLabel }}</NuxtLink>
                </dd>
                <dd class="tabular-nums" :class="placeLabel ? 'text-xs text-(--ui-text-muted)' : 'text-(--ui-text-highlighted)'">{{ place }}</dd>
                <dd v-if="detail?.metadata.location_source === 'manual'" class="text-xs text-(--ui-text-muted)">{{ $t('lens.location.manualNote') }}</dd>
                <dd class="mt-2 h-32 overflow-hidden rounded-lg ring-1 ring-(--ui-border)">
                  <LensMap :key="current.id" mode="pick" compact :pick="{ latitude: detail!.metadata.latitude!, longitude: detail!.metadata.longitude! }" />
                </dd>
              </template>
              <dd v-else class="text-sm text-(--ui-text-muted)">{{ detail?.metadata.location_source === 'removed' ? $t('lens.location.hiddenNote') : $t('lens.location.none') }}</dd>
              <dd v-if="detail && mine && view !== 'trash'" class="mt-1.5 flex flex-wrap gap-1">
                <UButton size="xs" color="neutral" variant="soft" icon="i-lucide-map-pin-pen" @click="locating = true">{{ place ? $t('lens.location.edit') : $t('lens.location.add') }}</UButton>
                <UButton v-if="place" size="xs" color="neutral" variant="ghost" icon="i-lucide-map-pin-off" @click="setLocation('remove')">{{ $t('lens.location.hide') }}</UButton>
                <UButton v-if="detail.metadata.location_source === 'manual' || detail.metadata.location_source === 'removed'" size="xs" color="neutral" variant="ghost" icon="i-lucide-undo-2" @click="setLocation('reset')">{{ detail.metadata.file_location ? $t('lens.location.restore') : $t('lens.location.clear') }}</UButton>
              </dd>
            </div>
          </div>
          <div v-if="detail?.text?.lines.length" class="flex gap-3">
            <UIcon name="i-lucide-scan-text" class="mt-0.5 size-4 shrink-0 text-(--ui-text-muted)" />
            <div class="min-w-0 flex-1">
              <button type="button" class="flex items-center gap-1 text-xs text-(--ui-text-muted) hover:text-(--ui-text)" :aria-expanded="showText" @click="showText = !showText">
                {{ $t('lens.info.textInPhoto', detail.text.lines.length) }}<UIcon :name="showText ? 'i-lucide-chevron-up' : 'i-lucide-chevron-down'" class="size-3.5" />
              </button>
              <ul v-if="showText" class="mt-1.5 space-y-0.5 text-sm" dir="auto">
                <li v-for="(l, i) in detail.text.lines" :key="i" dir="auto" class="break-words">{{ l.text }}</li>
              </ul>
            </div>
          </div>
          <div v-if="detail?.albums.length" class="flex gap-3">
            <UIcon name="i-lucide-book-image" class="mt-0.5 size-4 shrink-0 text-(--ui-text-muted)" />
            <div>
              <dt class="sr-only">{{ $t('lens.nav.albums') }}</dt>
              <dd class="flex flex-wrap gap-1.5">
                <UBadge v-for="a in detail.albums" :key="a.id" color="neutral" variant="soft" class="cursor-pointer" @click="navigateTo(`/lens/albums/${a.id}`)">{{ a.title }}</UBadge>
              </dd>
            </div>
          </div>
          <div class="flex gap-3">
            <UIcon name="i-lucide-cloud-upload" class="mt-0.5 size-4 shrink-0 text-(--ui-text-muted)" />
            <div>
              <dt class="text-xs text-(--ui-text-muted)">{{ $t('lens.info.uploaded') }}</dt>
              <dd>{{ detail ? f.date(detail.uploaded_at) : '…' }}</dd>
            </div>
          </div>
        </dl>
      </aside>
    </template>
  </UModal>
  <LensLocationDialog v-if="locating" :ids="[current.id]" :start="detail?.metadata.latitude != null ? { latitude: detail.metadata.latitude, longitude: detail.metadata.longitude! } : null" @close="locating = false" @saved="onLocated" />
  <UModal v-model:open="linking" :title="$t('shareLinks.shareTitle', { name: current.filename })">
    <template #body><ShareLinks type="lens_asset" :id="current.id" /></template>
  </UModal>
</template>
