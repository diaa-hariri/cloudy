<script setup lang="ts">
import type { Activity } from '~/utils/types'

// Connection and sync status (top bar). Each state is reported separately and only from facts:
// - this device: offline (the browser says so);
// - the server: unreachable (the last check failed) or its storage unavailable;
// - transfers: this tab's uploads (queued, sending, paused or failed);
// - processing: work the server reports for this account (imports, previews being prepared).
// "Connected" is shown only when the server answered, and it never claims files are synchronised: the
// web app keeps no local copies; device sync belongs to the future native apps.
const POLL_MS = 30_000
const BUSY_POLL_MS = 8_000
const { t } = useI18n()
const fmt = useFormat()
const api = useApi()
const uploads = useUploads()
const activity = ref<Activity | null>(null)
const reachable = ref<boolean | null>(null)
const online = ref(true)
const checkedAt = ref<Date | null>(null)
let timer: ReturnType<typeof setTimeout> | undefined

async function check() {
  clearTimeout(timer)
  try {
    activity.value = await api.get<Activity>('/activity')
    reachable.value = true
  } catch (e) {
    // A refused request (401, 403) still proves the server answers.
    reachable.value = (e as { status?: number }).status ? (e as { status: number }).status < 500 : false
  }
  checkedAt.value = new Date()
  const busy = processing.value > 0 || uploads.active.value.length > 0
  if (document.visibilityState === 'visible') timer = setTimeout(check, busy ? BUSY_POLL_MS : POLL_MS)
}

const onLine = () => {
  online.value = navigator.onLine
  if (online.value) check()
}
const onVisible = () => document.visibilityState === 'visible' && check()
onMounted(() => {
  online.value = navigator.onLine
  window.addEventListener('online', onLine)
  window.addEventListener('offline', onLine)
  document.addEventListener('visibilitychange', onVisible)
  check()
})
onBeforeUnmount(() => {
  clearTimeout(timer)
  window.removeEventListener('online', onLine)
  window.removeEventListener('offline', onLine)
  document.removeEventListener('visibilitychange', onVisible)
})
watch(() => uploads.active.value.length, (now, before) => {
  if (now && !before) check()
})

const counters = computed(() => activity.value?.counters ?? {})
const processing = computed(() => Object.values(counters.value).reduce((a, b) => a + b, 0))
// Items the server could not prepare: reported in the panel, never counted as work in progress.
const failedPreparing = computed(() => activity.value?.problems?.lens_failed ?? 0)
const sending = computed(() => uploads.active.value.length)
const stalled = computed(() => uploads.items.value.filter((i) => i.state === 'paused' || i.state === 'failed').length)

type State = { key: string; icon: string; tone: string; label: string }
const state = computed<State>(() => {
  if (!online.value) return { key: 'offline', icon: 'i-lucide-cloud-off', tone: 'text-(--ui-error)', label: t('sync.offline') }
  if (reachable.value === false) return { key: 'unreachable', icon: 'i-lucide-cloud-alert', tone: 'text-(--ui-error)', label: t('sync.unreachable') }
  if (reachable.value === null) return { key: 'checking', icon: 'i-lucide-cloud', tone: 'text-(--ui-text-muted)', label: t('sync.checking') }
  if (activity.value && !activity.value.storage_ready) return { key: 'storage', icon: 'i-lucide-cloud-alert', tone: 'text-(--ui-warning)', label: t('sync.storageDown') }
  if (sending.value) return { key: 'uploading', icon: 'i-lucide-cloud-upload', tone: 'text-(--cloudy-accent)', label: t('sync.uploading', { count: sending.value }, sending.value) }
  if (stalled.value) return { key: 'stalled', icon: 'i-lucide-cloud-alert', tone: 'text-(--ui-warning)', label: t('sync.stalled', { count: stalled.value }, stalled.value) }
  if (processing.value) return { key: 'processing', icon: 'i-lucide-cloud-cog', tone: 'text-(--cloudy-accent)', label: t('sync.processing') }
  return { key: 'connected', icon: 'i-lucide-cloud-check', tone: 'text-(--ui-success)', label: t('sync.connected') }
})
const quiet = computed(() => state.value.key === 'connected' || state.value.key === 'checking')
</script>

<template>
  <UPopover :content="{ align: 'end', sideOffset: 10 }" :ui="{ content: 'w-[min(340px,calc(100vw-1.5rem))] rounded-[20px] p-4 shadow-[var(--cloudy-shadow-sheet)]' }">
    <button
      type="button"
      class="flex h-11 min-w-11 items-center justify-center gap-2 rounded-control border border-(--ui-border) bg-(--ui-bg) text-sm font-medium text-(--ui-text) transition-colors hover:bg-(--ui-bg-elevated)"
      :class="quiet ? '' : 'px-3'"
      :aria-label="$t('sync.title') + ': ' + state.label"
    >
      <UIcon :name="state.icon" class="size-5 shrink-0" :class="[state.tone, state.key === 'uploading' || state.key === 'processing' ? 'motion-safe:animate-pulse' : '']" />
      <!-- The usual state is an icon (the design's top bar holds only the bell); anything else is spelled out. -->
      <span v-if="!quiet" class="hidden max-w-44 truncate xl:inline">{{ state.label }}</span>
    </button>
    <template #content>
      <h2 class="font-title text-lg font-semibold text-(--ui-text-highlighted)">{{ $t('sync.title') }}</h2>
      <dl class="mt-3 space-y-3 text-sm">
        <div class="flex gap-3">
          <UIcon :name="online ? 'i-lucide-wifi' : 'i-lucide-wifi-off'" class="mt-0.5 size-4 shrink-0" :class="online ? 'text-(--ui-success)' : 'text-(--ui-error)'" />
          <div><dt class="font-medium">{{ $t('sync.device') }}</dt><dd class="text-(--ui-text-muted)">{{ online ? $t('sync.deviceOnline') : $t('sync.deviceOffline') }}</dd></div>
        </div>
        <div class="flex gap-3">
          <UIcon name="i-lucide-server" class="mt-0.5 size-4 shrink-0" :class="reachable ? 'text-(--ui-success)' : 'text-(--ui-error)'" />
          <div>
            <dt class="font-medium">{{ $t('sync.server') }}</dt>
            <dd class="text-(--ui-text-muted)">
              {{ reachable === null ? $t('sync.checking') : reachable ? (activity?.storage_ready === false ? $t('sync.storageDown') : $t('sync.serverOk')) : $t('sync.unreachable') }}
            </dd>
          </div>
        </div>
        <div class="flex gap-3">
          <UIcon name="i-lucide-arrow-up-down" class="mt-0.5 size-4 shrink-0 text-(--cloudy-icon)" />
          <div>
            <dt class="font-medium">{{ $t('sync.transfers') }}</dt>
            <dd class="text-(--ui-text-muted)">
              {{ sending ? $t('sync.uploading', { count: sending }, sending) : stalled ? $t('sync.stalled', { count: stalled }, stalled) : $t('sync.noTransfers') }}
            </dd>
          </div>
        </div>
        <div class="flex gap-3">
          <UIcon name="i-lucide-cpu" class="mt-0.5 size-4 shrink-0 text-(--cloudy-icon)" />
          <div>
            <dt class="font-medium">{{ $t('sync.processingTitle') }}</dt>
            <dd class="text-(--ui-text-muted)">
              <template v-if="processing">
                <span v-if="counters.lens_imports" class="block">{{ $t('sync.imports', { count: counters.lens_imports }, counters.lens_imports) }}</span>
                <span v-if="counters.lens_preparing" class="block">{{ $t('sync.preparing', { count: counters.lens_preparing }, counters.lens_preparing) }}</span>
                <span v-if="counters.lens_deleting" class="block">{{ $t('sync.deleting', { count: counters.lens_deleting }, counters.lens_deleting) }}</span>
                <span v-if="counters.lens_videos" class="block">{{ $t('sync.converting', { count: counters.lens_videos }, counters.lens_videos) }}</span>
                <span v-if="counters.lens_analysing" class="block">{{ $t('sync.analysing', { count: counters.lens_analysing }, counters.lens_analysing) }}</span>
              </template>
              <template v-else>{{ $t('sync.nothingProcessing') }}</template>
              <span v-if="failedPreparing" class="block text-(--ui-warning)">{{ $t('sync.failedPreparing', { count: failedPreparing }, failedPreparing) }}</span>
            </dd>
          </div>
        </div>
      </dl>
      <p class="mt-4 text-xs text-(--ui-text-dimmed)">{{ $t('sync.note') }}</p>
      <p v-if="checkedAt" class="mt-1 text-xs text-(--ui-text-dimmed)">{{ $t('sync.checkedAt', { time: fmt.clock(checkedAt) }) }}</p>
    </template>
  </UPopover>
</template>
