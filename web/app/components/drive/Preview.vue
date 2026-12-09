<script setup lang="ts">
import { fileKind, previewable } from '~/utils/files'
import type { DriveNode } from '~/utils/types'

// Full-screen viewer. Media streams from the transfer service (Range requests), PDFs render with pdf.js,
// text shows its first 256 KiB, other files show their details and a download. Arrow keys move between
// the files of the listing.
const props = defineProps<{ item: DriveNode; items: DriveNode[] }>()
const emit = defineEmits<{ close: []; navigate: [node: DriveNode]; share: [node: DriveNode] }>()
const drive = useDrive()
const f = useFormat()
const toast = useToast()
const errorText = useErrorText()
const TEXT_LIMIT = 256 * 1024

const kind = computed(() => fileKind(props.item))
// The content route redirects to a fresh single-purpose link each time, so nothing is cached stale.
const src = computed(() => drive.contentUrl(props.item.id))
const list = computed(() => props.items.filter((i) => i.kind === 'file'))
const pdfUrl = ref<string | null>(null)
// Office documents preview through their PDF rendition (made on the server by the office worker).
const isOffice = computed(() => ['document', 'sheet', 'slides'].includes(kind.value))
// While the rendition is being made, ask again every few seconds and switch to it when ready.
const fresh = ref<DriveNode | null>(null)
let polling: ReturnType<typeof setInterval> | undefined
watch(
  () => [props.item.id, props.item.doc_status] as const,
  ([id, status]) => {
    clearInterval(polling)
    fresh.value = null
    if (!isOffice.value || status !== 'pending') return
    polling = setInterval(async () => {
      const node = await drive.node(id).catch(() => null)
      if (node && node.doc_status !== 'pending') {
        clearInterval(polling)
        fresh.value = node
        pdfUrl.value = node.doc ?? null
      }
    }, 4000)
  },
  { immediate: true },
)
onBeforeUnmount(() => clearInterval(polling))
const canPreview = computed(() => {
  if (previewable(kind.value)) return true
  const status = fresh.value?.doc_status ?? props.item.doc_status
  return isOffice.value && (!!pdfUrl.value || !!props.item.doc || status === 'pending')
})
const pdf = ref<{ setZoom: (z: number) => void; zoom: number } | null>(null)
const index = computed(() => list.value.findIndex((i) => i.id === props.item.id))
const light = 'size-10 justify-center rounded-control bg-white/10 text-white hover:bg-white/20'
// Design 44: the details panel stands beside the file on wide screens and opens by default there.
const details = ref(false)
onMounted(() => (details.value = window.matchMedia('(min-width: 1024px)').matches))
const { t } = useI18n()
// Where the file is: from the list when it knows, else from the item's breadcrumbs (one request per file).
const crumbs = ref<{ id: string; name: string; is_root: boolean }[] | null>(null)
watch(
  () => props.item.id,
  async (id) => {
    crumbs.value = props.item.location ?? null
    if (crumbs.value) return
    const n = await drive.node(id).catch(() => null)
    if (n && id === props.item.id) crumbs.value = n.breadcrumbs?.slice(0, -1) ?? null
  },
  { immediate: true },
)
// "Mon Drive › Projets › Cloudy · 2,5 Mo".
const subtitle = computed(() => {
  const where = (crumbs.value || []).map((c) => (c.is_root ? t('drive.nav.mine') : c.name)).join(' › ')
  return [where, f.bytes(props.item.size)].filter(Boolean).join(' · ')
})
const favorite = ref(props.item.favorite)
watch(() => props.item, (n) => (favorite.value = n.favorite))
async function toggleFavorite() {
  const on = !favorite.value
  favorite.value = on
  try {
    await drive.favorite(props.item.id, on)
    drive.changed()
  } catch (e) {
    favorite.value = !on
    toast.add({ title: errorText(e), color: 'error' })
  }
}
const text = ref<string | null>(null)
const truncated = ref(false)
const failed = ref(false)

watch(
  () => props.item.id,
  async () => {
    failed.value = false
    text.value = null
    pdfUrl.value = null
    if (isOffice.value) {
      pdfUrl.value = props.item.doc ?? null
      return
    }
    if (kind.value === 'pdf') {
      try {
        pdfUrl.value = (await drive.link(props.item.id, false)).url
      } catch {
        failed.value = true
      }
      return
    }
    if (kind.value !== 'text' && kind.value !== 'code') return
    try {
      const r = await fetch(src.value, { headers: { Range: `bytes=0-${TEXT_LIMIT - 1}` } })
      if (!r.ok) throw new Error(String(r.status))
      const buf = await r.arrayBuffer()
      truncated.value = props.item.size > buf.byteLength
      text.value = new TextDecoder('utf-8', { fatal: false }).decode(buf)
    } catch {
      failed.value = true
    }
  },
  { immediate: true },
)

function step(by: number) {
  const next = list.value[index.value + by]
  if (next) emit('navigate', next)
}
function onKey(e: KeyboardEvent) {
  if (e.key === 'Escape') emit('close')
  const rtl = document.documentElement.dir === 'rtl'
  if (e.key === 'ArrowRight') step(rtl ? -1 : 1)
  if (e.key === 'ArrowLeft') step(rtl ? 1 : -1)
}
onMounted(() => window.addEventListener('keydown', onKey))
onBeforeUnmount(() => window.removeEventListener('keydown', onKey))
async function download() {
  try {
    await downloadNode(drive, props.item.id)
  } catch (e) {
    toast.add({ title: errorText(e), color: 'error' })
  }
}
</script>

<template>
  <UModal :open="true" fullscreen :close="false" :title="item.name" :ui="{ content: 'bg-stratus-950 text-white', header: 'hidden', body: 'p-0 sm:p-0 flex flex-col h-full' }" @update:open="(v: boolean) => !v && emit('close')">
    <template #body>
      <!-- Design 44: the viewer's controls are 40 px rounded squares on a light veil, as in Lens. -->
      <header class="flex items-center gap-2 px-3 py-3 sm:px-4">
        <UButton icon="i-lucide-x" color="neutral" variant="ghost" :class="light" :aria-label="$t('common.close')" @click="emit('close')" />
        <DriveIcon :node="item" size="sm" class="ms-1" />
        <div class="min-w-0 flex-1 px-1">
          <h2 class="truncate text-[15px] font-semibold">{{ item.name }}</h2>
          <p class="truncate text-xs text-white/60">{{ subtitle }}</p>
        </div>
        <template v-if="(kind === 'pdf' || isOffice) && pdf">
          <UButton icon="i-lucide-zoom-out" color="neutral" variant="ghost" :class="light" class="max-sm:hidden" :aria-label="$t('drive.preview.zoomOut')" @click="pdf.setZoom(pdf.zoom - 0.25)" />
          <UButton icon="i-lucide-zoom-in" color="neutral" variant="ghost" :class="light" class="max-sm:hidden" :aria-label="$t('drive.preview.zoomIn')" @click="pdf.setZoom(pdf.zoom + 0.25)" />
        </template>
        <UButton v-if="!item.trashed" icon="i-lucide-star" color="neutral" variant="ghost" :class="[light, favorite ? 'text-amber-300 [&_svg]:fill-current' : '']" :aria-label="favorite ? $t('drive.actions.unstar') : $t('drive.actions.star')" :aria-pressed="favorite" @click="toggleFavorite" />
        <UButton v-if="item.role === 'owner' && !item.trashed" icon="i-lucide-user-plus" color="neutral" variant="ghost" :class="light" :aria-label="$t('drive.actions.share')" @click="emit('share', item)" />
        <UButton icon="i-lucide-download" color="neutral" variant="ghost" :class="light" :aria-label="$t('drive.actions.download')" @click="download" />
        <UButton icon="i-lucide-info" color="neutral" variant="ghost" :class="[light, details ? 'bg-white text-stratus-950 hover:bg-white/90' : '']" :aria-label="$t('drive.actions.details')" :aria-pressed="details" @click="details = !details" />
      </header>
      <div class="flex min-h-0 flex-1 max-lg:flex-col">
      <div class="flex min-h-0 min-w-0 flex-1 flex-col">
      <div class="relative flex min-h-0 flex-1 items-center justify-center px-4 pb-4 sm:px-16">
        <UButton v-if="index > 0" icon="i-lucide-chevron-left" size="xl" color="neutral" variant="ghost" class="absolute start-3 z-10 size-11 justify-center rounded-full bg-white/10 text-white hover:bg-white/20 rtl:rotate-180" :aria-label="$t('drive.preview.previous')" @click="step(-1)" />
        <UButton v-if="index >= 0 && index < list.length - 1" icon="i-lucide-chevron-right" size="xl" color="neutral" variant="ghost" class="absolute end-3 z-10 size-11 justify-center rounded-full bg-white/10 text-white hover:bg-white/20 rtl:rotate-180" :aria-label="$t('drive.preview.next')" @click="step(1)" />

        <p v-if="failed" class="text-sm text-white/70">{{ $t('drive.preview.failed') }}</p>
        <div v-else-if="!canPreview" class="max-w-sm text-center">
          <DriveIcon :node="item" size="lg" class="mx-auto" />
          <p class="mt-5 font-medium">{{ item.name }}</p>
          <p class="mt-1 text-sm text-white/60">{{ $t('drive.preview.none') }}</p>
          <UButton class="mt-5" icon="i-lucide-download" @click="download">{{ $t('drive.actions.download') }}</UButton>
        </div>
        <div v-else-if="isOffice && !pdfUrl" class="max-w-sm text-center" role="status">
          <DriveIcon :node="item" size="lg" class="mx-auto" />
          <p class="mt-5 font-medium">{{ item.name }}</p>
          <p class="mt-1 flex items-center justify-center gap-2 text-sm text-white/60"><UIcon name="i-lucide-loader-circle" class="size-4 animate-spin" />{{ $t('drive.preview.preparing') }}</p>
          <UButton class="mt-5" icon="i-lucide-download" color="neutral" variant="outline" @click="download">{{ $t('drive.actions.download') }}</UButton>
        </div>
        <DrivePdf v-else-if="(kind === 'pdf' || isOffice) && pdfUrl" ref="pdf" :key="`${item.id}:${item.content_version}`" :url="pdfUrl" @failed="failed = true" />
        <img v-else-if="kind === 'image'" :key="`${item.id}:${item.content_version}`" :src="src" :alt="item.name" class="max-h-full max-w-full object-contain" @error="failed = true">
        <video v-else-if="kind === 'video'" :key="`${item.id}:${item.content_version}`" :src="src" :poster="item.preview || undefined" controls autoplay playsinline class="max-h-full max-w-full" @error="failed = true" />
        <div v-else-if="kind === 'audio'" class="w-full max-w-md text-center">
          <DriveIcon :node="item" size="lg" class="mx-auto" />
          <audio :key="`${item.id}:${item.content_version}`" :src="src" controls autoplay class="mt-6 w-full" @error="failed = true" />
        </div>
        <div v-else-if="text !== null" class="h-full w-full max-w-4xl overflow-auto rounded-lg bg-(--ui-bg) text-(--ui-text)">
          <pre class="whitespace-pre-wrap break-words p-5 font-mono text-[13px] leading-relaxed" dir="auto">{{ text }}</pre>
          <p v-if="truncated" class="border-t border-(--ui-border) px-5 py-2 text-xs text-(--ui-text-muted)">{{ $t('drive.preview.truncated') }}</p>
        </div>
        <UIcon v-else name="i-lucide-loader-circle" class="size-6 animate-spin text-white/70" />
      </div>
      <p v-if="list.length > 1 && index >= 0" class="mx-auto mb-3 rounded-full bg-white/10 px-3 py-1 text-xs font-medium tabular-nums text-white/80">{{ $t('drive.preview.position', { n: index + 1, total: list.length }) }}</p>
      </div>
      <DriveDetails v-if="details" inline :item="item" :where="crumbs" class="max-lg:max-h-[45%] max-lg:border-t max-lg:border-white/10" @share="emit('share', item)" />
      </div>
    </template>
  </UModal>
</template>
