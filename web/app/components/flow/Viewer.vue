<script setup lang="ts">
import { fileKind, previewable } from '~/utils/files'
import type { FlowFile } from '~/utils/types'

// A file of a conversation, full screen: shown as Drive shows it (pictures, films, sounds, PDF and office documents,
// text), with its download. Its links are asked for when it opens and stop with the access to the task.
const props = defineProps<{ file: FlowFile }>()
const emit = defineEmits<{ close: [] }>()
const { link, contentUrl } = useFlowActivity()
const f = useFormat()
const toast = useToast()
const errorText = useErrorText()
const TEXT_LIMIT = 256 * 1024
const node = computed(() => ({ kind: 'file', name: props.file.filename, content_type: props.file.content_type }))
const kind = computed(() => fileKind(node.value))
const office = computed(() => ['document', 'sheet', 'slides'].includes(kind.value))
const src = computed(() => contentUrl(props.file.id))
const pdf = ref<string | null>(null)
const text = ref<string | null>(null)
const cut = ref(false)
const failed = ref(false)
const light = 'size-10 justify-center rounded-control bg-white/10 text-white hover:bg-white/20'
watch(() => [props.file.id, props.file.doc], async () => {
  if (office.value) return void (pdf.value = props.file.doc)
  try {
    if (kind.value === 'pdf') pdf.value ??= (await link(props.file.id, false)).url
    if (kind.value !== 'text' && kind.value !== 'code') return
    const r = await fetch(src.value, { headers: { Range: `bytes=0-${TEXT_LIMIT - 1}` } })
    if (!r.ok) throw new Error(String(r.status))
    const bytes = await r.arrayBuffer()
    cut.value = props.file.size > bytes.byteLength
    text.value = new TextDecoder().decode(bytes)
  } catch {
    failed.value = true
  }
}, { immediate: true })
async function download() {
  try {
    startDownload((await link(props.file.id, true)).url)
  } catch (e) {
    toast.add({ title: errorText(e), color: 'error' })
  }
}
</script>

<template>
  <UModal :open="true" fullscreen :close="false" :title="file.filename" :ui="{ content: 'bg-stratus-950 text-white', header: 'hidden', body: 'p-0 sm:p-0 flex flex-col h-full' }" @update:open="(v: boolean) => !v && emit('close')">
    <template #body>
      <header class="flex items-center gap-2 px-3 py-3 sm:px-4">
        <UButton icon="i-lucide-x" color="neutral" variant="ghost" :class="light" :aria-label="$t('common.close')" @click="emit('close')" />
        <DriveIcon :node="node" size="sm" class="ms-1" />
        <div class="min-w-0 flex-1 px-1"><h2 class="truncate text-[15px] font-semibold"><bdi>{{ file.filename }}</bdi></h2><p class="truncate text-xs text-white/60">{{ f.bytes(file.size) }}</p></div>
        <UButton icon="i-lucide-download" color="neutral" variant="ghost" :class="light" :aria-label="$t('drive.actions.download')" @click="download" />
      </header>
      <div class="relative flex min-h-0 flex-1 items-center justify-center px-4 pb-4 sm:px-16">
        <p v-if="failed" class="text-sm text-white/70">{{ $t('drive.preview.failed') }}</p>
        <LazyDrivePdf v-else-if="pdf" :key="file.id" :url="pdf" @failed="failed = true" />
        <div v-else-if="(!previewable(kind) && !office) || (office && !file.preparing)" class="max-w-sm text-center">
          <DriveIcon :node="node" size="lg" class="mx-auto" />
          <p class="mt-5 text-sm text-white/60">{{ $t('drive.preview.none') }}</p>
          <UButton class="mt-5" icon="i-lucide-download" @click="download">{{ $t('drive.actions.download') }}</UButton>
        </div>
        <p v-else-if="office" class="flex items-center gap-2 text-sm text-white/60" role="status"><UIcon name="i-lucide-loader-circle" class="size-4 animate-spin" />{{ $t('drive.preview.preparing') }}</p>
        <img v-else-if="kind === 'image'" :src="file.preview || src" :alt="file.filename" class="max-h-full max-w-full object-contain" @error="failed = true">
        <video v-else-if="kind === 'video'" :src="src" :poster="file.preview || undefined" controls playsinline class="max-h-full max-w-full" @error="failed = true" />
        <audio v-else-if="kind === 'audio'" :src="src" controls class="w-full max-w-md" @error="failed = true" />
        <div v-else-if="text !== null" class="h-full w-full max-w-4xl overflow-auto rounded-lg bg-(--ui-bg) text-(--ui-text)" tabindex="0">
          <pre class="whitespace-pre-wrap break-words p-5 font-mono text-[13px] leading-relaxed" dir="auto">{{ text }}</pre>
          <p v-if="cut" class="border-t border-(--ui-border) px-5 py-2 text-xs text-(--ui-text-muted)">{{ $t('drive.preview.truncated') }}</p>
        </div>
        <UIcon v-else name="i-lucide-loader-circle" class="size-6 animate-spin text-white/70" />
      </div>
    </template>
  </UModal>
</template>
