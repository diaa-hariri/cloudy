<script setup lang="ts">
import type { PDFDocumentLoadingTask, PDFDocumentProxy } from 'pdfjs-dist'

// PDF pages drawn by pdf.js in the app (no browser plug-in, same in every browser, no eval under the CSP,
// loaded only when a PDF is opened). The file is read in ranges; pages render as they come into view.
const props = defineProps<{ url: string }>()
const emit = defineEmits<{ failed: [] }>()
const pages = ref(0)
const zoom = ref(1)
const root = ref<HTMLElement>()
let doc: PDFDocumentProxy | null = null
let task: PDFDocumentLoadingTask | null = null
let observer: IntersectionObserver | null = null
const drawn = new Map<number, number>() // page → zoom it was drawn at

async function load() {
  try {
    const pdfjs = await import('pdfjs-dist')
    const worker = (await import('pdfjs-dist/build/pdf.worker.min.mjs?url')).default
    pdfjs.GlobalWorkerOptions.workerSrc = worker
    task = pdfjs.getDocument({ url: props.url, disableAutoFetch: true, rangeChunkSize: 1 << 20 })
    doc = await task.promise
    pages.value = doc.numPages
    await nextTick()
    observer = new IntersectionObserver((entries) => {
      for (const e of entries) if (e.isIntersecting) draw(Number((e.target as HTMLElement).dataset.page))
    }, { root: root.value, rootMargin: '600px 0px' })
    root.value?.querySelectorAll('[data-page]').forEach((el) => observer!.observe(el))
  } catch {
    emit('failed')
  }
}

async function draw(n: number) {
  if (!doc || drawn.get(n) === zoom.value) return
  drawn.set(n, zoom.value)
  const page = await doc.getPage(n)
  const box = root.value?.querySelector<HTMLElement>(`[data-page="${n}"]`)
  const canvas = box?.querySelector('canvas')
  if (!box || !canvas) return
  const base = page.getViewport({ scale: 1 })
  const width = Math.min(root.value!.clientWidth - 32, 1100) * zoom.value
  const viewport = page.getViewport({ scale: (width / base.width) * window.devicePixelRatio })
  canvas.width = Math.floor(viewport.width)
  canvas.height = Math.floor(viewport.height)
  canvas.style.width = `${Math.floor(viewport.width / window.devicePixelRatio)}px`
  box.style.aspectRatio = `${base.width} / ${base.height}`
  await page.render({ canvas, viewport }).promise.catch(() => drawn.delete(n))
}

function setZoom(z: number) {
  zoom.value = Math.min(3, Math.max(0.5, z))
  root.value?.querySelectorAll<HTMLElement>('[data-page]').forEach((el) => {
    const r = el.getBoundingClientRect()
    if (r.bottom > -600 && r.top < window.innerHeight + 600) draw(Number(el.dataset.page))
  })
}
defineExpose({ setZoom, zoom, pages })

onMounted(load)
onBeforeUnmount(() => {
  observer?.disconnect()
  task?.destroy()
})
</script>

<template>
  <div ref="root" class="h-full w-full overflow-auto" tabindex="0" :aria-label="$t('drive.preview.pdfPages', { count: pages })">
    <div v-if="!pages" class="grid h-full place-items-center" role="status"><UIcon name="i-lucide-loader-circle" class="size-6 animate-spin text-white/70" /></div>
    <div v-else class="mx-auto flex w-fit flex-col items-center gap-4 py-2">
      <div v-for="n in pages" :key="n" :data-page="n" class="relative bg-white shadow-lg" :style="{ width: `${Math.min((root?.clientWidth ?? 800) - 32, 1100) * zoom}px`, aspectRatio: '1 / 1.414' }">
        <canvas class="block h-auto w-full" :aria-label="$t('drive.preview.page', { n, count: pages })" role="img" />
      </div>
    </div>
  </div>
</template>
