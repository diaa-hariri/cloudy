<script setup lang="ts">
// Text recognition (Administration › Smart search): on/off, pause, Arabic, progress, the worker's memory
// and speed, the model and its licences, failures with retry, and reading everything again.
interface AdminOcr {
  settings: { enabled: boolean; paused: boolean; arabic: boolean; min_score: number; batch: number; threads: number; idle_unload: number }
  states: Record<string, number>
  with_text: number
  per_hour: number
  waiting_for_other_work: boolean
  worker: { rss?: number; peak_rss?: number; avg_ms?: number; assets?: number; loaded?: boolean; version?: string; seen_at?: number; reader_restarts?: number } | null
  failed: { asset: string; error: string; attempts: number; modified: string }[]
  model: { name: string; engine: string; languages: string; licence: string }
}
const api = useApi()
const f = useFormat()
const toast = useToast()
const errorText = useErrorText()
const { t } = useI18n()
const data = ref<AdminOcr | null>(null)
async function load() {
  data.value = await api.get<AdminOcr>('/admin/lens/ocr').catch(() => data.value)
}
onMounted(load)
let timer: ReturnType<typeof setInterval> | undefined
onMounted(() => (timer = setInterval(() => document.visibilityState === 'visible' && load(), 10_000)))
onBeforeUnmount(() => clearInterval(timer))
const saving = ref(false)
async function save(body: Partial<AdminOcr['settings']>) {
  saving.value = true
  try {
    data.value = await api.patch<AdminOcr>('/admin/lens/ocr', body)
    toast.add({ title: t('common.saved'), color: 'success' })
  } catch (e) {
    toast.add({ title: errorText(e), color: 'error' })
  } finally {
    saving.value = false
  }
}
const confirmReprocess = ref(false)
async function run(action: 'retry' | 'scan' | 'reprocess') {
  confirmReprocess.value = false
  try {
    const { count } = await api.post<{ count: number }>(`/admin/lens/ocr/${action}`, {})
    toast.add({ title: t(`admin.ocr.done.${action}`, { count }), color: 'success' })
    await load()
  } catch (e) {
    toast.add({ title: errorText(e), color: 'error' })
  }
}
const total = computed(() => (data.value ? Object.values(data.value.states).reduce((a, b) => a + b, 0) : 0))
const done = computed(() => data.value?.states.done ?? 0)
// The worker checks in before each batch (a batch takes minutes at most): ten silent minutes mean it is not running.
const silentFor = computed(() => {
  const seen = data.value?.worker?.seen_at
  return seen && Date.now() / 1000 - seen > 600 ? f.relative(new Date(seen * 1000).toISOString()) : null
})
const pending = computed(() => (data.value ? (data.value.states.pending ?? 0) + (data.value.states.processing ?? 0) + (data.value.states.new ?? 0) : 0))
const status = computed(() => {
  const d = data.value
  if (!d) return ''
  if (!d.settings.enabled) return t('admin.ocr.off')
  if (d.settings.paused) return t('admin.ocr.paused')
  if (pending.value && d.waiting_for_other_work) return t('admin.ocr.waiting')
  return pending.value ? t('admin.ocr.working', { count: pending.value }) : t('admin.ocr.idle')
})
</script>

<template>
  <section class="rounded-xl bg-(--ui-bg) p-6 ring-1 ring-(--ui-border)" aria-labelledby="ocr-admin">
    <div class="flex flex-wrap items-center gap-3">
      <h2 id="ocr-admin" class="me-auto flex items-center gap-2 font-semibold text-(--ui-text-highlighted)"><UIcon name="i-lucide-scan-text" class="size-4" />{{ $t('admin.ocr.title') }}</h2>
      <template v-if="data">
        <USwitch :model-value="data.settings.enabled" :label="$t('admin.faces.enabled')" :disabled="saving" @update:model-value="(v: boolean) => save({ enabled: v })" />
        <UButton v-if="data.settings.enabled" :icon="data.settings.paused ? 'i-lucide-play' : 'i-lucide-pause'" color="neutral" variant="outline" :loading="saving" @click="save({ paused: !data.settings.paused })">
          {{ data.settings.paused ? $t('admin.faces.resume') : $t('admin.faces.pause') }}
        </UButton>
      </template>
    </div>
    <USkeleton v-if="!data" class="mt-4 h-24" />
    <template v-else>
      <p class="mt-1 text-sm text-(--ui-text-muted)">{{ status }} · {{ $t('admin.ocr.progress', { done, total, text: data.with_text, rate: data.per_hour }) }}</p>
      <UProgress v-if="total" :model-value="done" :max="total" size="xs" class="mt-2 max-w-md" />
      <dl class="mt-4 grid grid-cols-2 gap-3 text-sm lg:grid-cols-4">
        <div class="rounded-lg bg-(--ui-bg-elevated)/60 p-3"><dt class="text-xs text-(--ui-text-muted)">{{ $t('admin.ocr.model') }}</dt><dd class="font-medium">{{ data.model.name }}</dd><dd class="text-xs text-(--ui-text-muted)">{{ data.model.engine }}</dd></div>
        <div class="rounded-lg bg-(--ui-bg-elevated)/60 p-3"><dt class="text-xs text-(--ui-text-muted)">{{ $t('admin.ocr.languages') }}</dt><dd>{{ data.model.languages }}</dd></div>
        <div class="rounded-lg bg-(--ui-bg-elevated)/60 p-3"><dt class="text-xs text-(--ui-text-muted)">{{ $t('admin.ocr.worker') }}</dt><dd class="tabular-nums">{{ data.worker ? $t('admin.ocr.workerStats', { rss: f.bytes(data.worker.rss ?? 0), peak: f.bytes(data.worker.peak_rss ?? 0), ms: data.worker.avg_ms ?? '–' }) : $t('admin.ocr.noWorker') }}</dd><dd v-if="silentFor" class="text-xs text-(--ui-warning)">{{ $t('admin.ocr.silent', { when: silentFor }) }}</dd><dd v-if="data.worker?.reader_restarts" class="text-xs text-(--ui-text-muted)">{{ $t('admin.ocr.restarts', data.worker.reader_restarts) }}</dd></div>
        <div class="rounded-lg bg-(--ui-bg-elevated)/60 p-3"><dt class="text-xs text-(--ui-text-muted)">{{ $t('admin.ocr.licence') }}</dt><dd class="text-xs">{{ data.model.licence }}</dd></div>
      </dl>
      <div class="mt-4 flex flex-wrap items-center gap-x-5 gap-y-2">
        <USwitch :model-value="data.settings.arabic" :label="$t('admin.ocr.arabic')" :description="$t('admin.ocr.arabicHelp')" :disabled="saving" @update:model-value="(v: boolean) => save({ arabic: v })" />
        <UButton color="neutral" variant="outline" icon="i-lucide-scan" @click="run('scan')">{{ $t('admin.ocr.scan') }}</UButton>
        <UButton v-if="data.states.failed" color="neutral" variant="outline" icon="i-lucide-rotate-ccw" @click="run('retry')">{{ $t('admin.ocr.retry', { count: data.states.failed }) }}</UButton>
        <UButton color="neutral" variant="ghost" icon="i-lucide-refresh-cw" @click="confirmReprocess = true">{{ $t('admin.ocr.reprocess') }}</UButton>
      </div>
      <ul v-if="data.failed.length" class="mt-4 divide-y divide-(--ui-border) text-xs">
        <li v-for="x in data.failed.slice(0, 10)" :key="x.asset" class="flex gap-3 py-1.5"><span class="font-mono text-(--ui-text-muted)">{{ x.asset.slice(0, 8) }}</span><span class="min-w-0 flex-1 truncate">{{ x.error }}</span><span class="tabular-nums text-(--ui-text-muted)">{{ x.attempts }}×</span></li>
      </ul>
    </template>
    <UModal v-model:open="confirmReprocess" :title="$t('admin.ocr.reprocessTitle')" :description="$t('admin.ocr.reprocessBody')">
      <template #footer>
        <div class="flex w-full justify-end gap-2">
          <UButton color="neutral" variant="ghost" @click="confirmReprocess = false">{{ $t('common.cancel') }}</UButton>
          <UButton @click="run('reprocess')">{{ $t('admin.ocr.reprocess') }}</UButton>
        </div>
      </template>
    </UModal>
  </section>
</template>
