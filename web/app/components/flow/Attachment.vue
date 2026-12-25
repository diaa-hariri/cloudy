<script setup lang="ts">
import type { FlowFile } from '~/utils/types'

// A file in a message: a picture or a film shows itself, anything else is a card. Both open the viewer.
const props = defineProps<{ file: FlowFile }>()
const emit = defineEmits<{ open: [] }>()
const { link } = useFlowActivity()
const f = useFormat()
const toast = useToast()
const errorText = useErrorText()
const visual = computed(() => /^(image|video)\//.test(props.file.content_type) && (!!props.file.thumb || props.file.preparing))
const ratio = computed(() => (props.file.width && props.file.height ? Math.min(1.9, Math.max(0.7, props.file.width / props.file.height)) : 4 / 3))
async function download() {
  try {
    startDownload((await link(props.file.id, true)).url)
  } catch (e) {
    toast.add({ title: errorText(e), color: 'error' })
  }
}
</script>

<template>
  <button v-if="visual" type="button" class="relative block w-full max-w-60 overflow-hidden rounded-xl bg-(--ui-bg-accented)" :style="{ aspectRatio: String(ratio) }" :aria-label="$t('flow.talk.open', { name: file.filename })" @click="emit('open')">
    <img v-if="file.thumb" :src="file.preview || file.thumb" alt="" loading="lazy" class="size-full object-cover">
    <span v-else class="flex size-full items-center justify-center" role="status" :aria-label="$t('drive.preview.preparing')"><UIcon name="i-lucide-image" class="size-7 text-(--ui-text-dimmed)" /></span>
    <span v-if="file.content_type.startsWith('video/')" class="absolute inset-0 flex items-center justify-center"><span class="flex size-11 items-center justify-center rounded-full bg-black/55 text-white"><UIcon name="i-lucide-play" class="size-5" /></span></span>
  </button>
  <div v-else class="flex w-full max-w-72 items-center gap-1 rounded-xl border border-(--ui-border) bg-(--ui-bg) p-1.5">
    <button type="button" class="flex min-w-0 flex-1 items-center gap-2.5 rounded-lg p-1 text-start" @click="emit('open')">
      <DriveIcon :node="{ kind: 'file', name: file.filename, content_type: file.content_type }" />
      <span class="min-w-0"><span class="sr-only">{{ $t('flow.talk.open', { name: file.filename }) }}</span><span class="block truncate text-[14px] font-medium text-(--ui-text-highlighted)" aria-hidden="true"><bdi>{{ file.filename }}</bdi></span><span class="block text-[12.5px] text-(--ui-text-muted)">{{ f.bytes(file.size) }}</span></span>
    </button>
    <UButton color="neutral" variant="ghost" icon="i-lucide-download" :aria-label="$t('flow.talk.download', { name: file.filename })" @click="download" />
  </div>
</template>
