<script setup lang="ts">
// One item opened through a share link: picture, video, PDF or office rendition, or a file card.
type Item = {
  id: string
  name?: string
  filename?: string
  kind: string
  content_type?: string | null
  size?: number | null
  thumb?: string | null
  preview?: string | null
  play?: string | null
  doc?: string | null
  doc_status?: string | null
  live_play?: string | null
}
const props = defineProps<{ item: Item; token: string; allowDownload: boolean }>()
const links = useLinks()
const f = useFormat()
const toast = useToast()
const errorText = useErrorText()
const original = ref<string | null>(null)
const live = ref(false)

const name = computed(() => props.item.name ?? props.item.filename ?? '')
const ct = computed(() => props.item.content_type ?? '')
const isPdf = computed(() => ct.value === 'application/pdf' || /\.pdf$/i.test(name.value))
const isVideo = computed(() => props.item.kind === 'video' || ct.value.startsWith('video/'))
const isImage = computed(() => props.item.kind === 'photo' || ct.value.startsWith('image/'))

// Originals (inline) only when the owner allows downloads: PDFs, and videos without a browser copy.
watch(
  () => props.item.id,
  async () => {
    original.value = null
    live.value = false
    if (!props.allowDownload) return
    if (isPdf.value || (isVideo.value && !props.item.play)) {
      original.value = (await links.download(props.token, props.item.id, false).catch(() => null))?.url ?? null
    }
  },
  { immediate: true },
)
async function save() {
  try {
    startDownload((await links.download(props.token, props.item.id, true)).url)
  } catch (e) {
    toast.add({ title: errorText(e), color: 'error' })
  }
}
</script>

<template>
  <div class="flex flex-col gap-3">
    <div class="flex items-center gap-3">
      <div class="min-w-0 flex-1">
        <p class="truncate font-medium text-(--ui-text-highlighted)"><bdi>{{ name }}</bdi></p>
        <p v-if="item.size" class="text-xs text-(--ui-text-muted)">{{ f.bytes(item.size) }}</p>
      </div>
      <UButton v-if="item.live_play" size="sm" color="neutral" variant="outline" icon="i-lucide-circle-play" :aria-pressed="live" @click="live = !live">{{ $t('lens.viewer.live') }}</UButton>
      <UButton v-if="allowDownload" size="sm" icon="i-lucide-download" @click="save">{{ $t('drive.actions.download') }}</UButton>
    </div>
    <div class="grid min-h-[50vh] place-items-center overflow-hidden rounded-xl bg-stratus-950">
      <video v-if="live && item.live_play" :src="item.live_play" autoplay playsinline class="max-h-[75vh] max-w-full" @ended="live = false" />
      <video v-else-if="isVideo && (item.play || original)" :src="(item.play || original)!" :poster="item.preview || undefined" controls playsinline class="max-h-[75vh] max-w-full" />
      <img v-else-if="isImage && item.preview" :src="item.preview" :alt="name" class="max-h-[75vh] max-w-full object-contain">
      <DrivePdf v-else-if="item.doc || (isPdf && original)" :key="item.id" :url="(item.doc || original)!" class="h-[75vh]" />
      <div v-else class="p-10 text-center text-white">
        <UIcon :name="item.doc_status === 'pending' ? 'i-lucide-loader-circle' : 'i-lucide-file'" class="size-10" :class="item.doc_status === 'pending' ? 'animate-spin' : ''" />
        <p class="mt-3 text-sm text-white/70">{{ item.doc_status === 'pending' ? $t('drive.preview.preparing') : allowDownload ? $t('drive.preview.none') : $t('shareLinks.public.viewOnlyNoPreview') }}</p>
      </div>
    </div>
  </div>
</template>
