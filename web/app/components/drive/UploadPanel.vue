<script setup lang="ts">
const uploads = useUploads()
const f = useFormat()
const { t } = useI18n()
const collapsed = ref(false)
const visible = computed(() => uploads.items.value.length > 0)
const running = computed(() => uploads.active.value.length)
const overall = computed(() => (uploads.totals.value.size ? Math.round((uploads.totals.value.sent / uploads.totals.value.size) * 100) : 100))
const failed = computed(() => uploads.items.value.filter((i) => i.state === 'failed').length)
const title = computed(() =>
  running.value ? t('drive.upload.running', { count: running.value }) : failed.value ? t('drive.upload.failedCount', { count: failed.value }) : t('drive.upload.finished'),
)
// Leaving the page would stop running uploads; the browser asks first.
function guard(e: BeforeUnloadEvent) {
  if (running.value) e.preventDefault()
}
useUnloadGuard(() => running.value > 0)
onMounted(() => window.addEventListener('beforeunload', guard))
onBeforeUnmount(() => window.removeEventListener('beforeunload', guard))
</script>

<template>
  <section
    v-if="visible"
    class="fixed bottom-4 end-4 z-50 w-[min(26rem,calc(100vw-2rem))] overflow-hidden rounded-xl bg-(--ui-bg) shadow-xl ring-1 ring-(--ui-border)"
    :aria-label="$t('drive.upload.panel')"
    aria-live="polite"
  >
    <header class="flex items-center gap-2 border-b border-(--ui-border) px-4 py-2.5">
      <UIcon :name="running ? 'i-lucide-loader-circle' : failed ? 'i-lucide-circle-alert' : 'i-lucide-circle-check'" class="size-4" :class="running ? 'animate-spin text-(--ui-primary)' : failed ? 'text-(--ui-error)' : 'text-(--ui-success)'" />
      <p class="flex-1 text-sm font-medium">{{ title }}</p>
      <span v-if="running" class="text-xs tabular-nums text-(--ui-text-muted)">{{ overall }} %</span>
      <UButton :icon="collapsed ? 'i-lucide-chevron-up' : 'i-lucide-chevron-down'" size="xs" color="neutral" variant="ghost" :aria-label="$t('drive.upload.toggle')" @click="collapsed = !collapsed" />
      <UButton v-if="!running" icon="i-lucide-x" size="xs" color="neutral" variant="ghost" :aria-label="$t('common.close')" @click="uploads.clear()" />
    </header>
    <ul v-show="!collapsed" class="max-h-72 divide-y divide-(--ui-border) overflow-y-auto">
      <li v-for="item in uploads.items.value" :key="item.id" class="px-4 py-2.5">
        <div class="flex items-center gap-2">
          <DriveIcon :node="{ kind: 'file', name: item.name, content_type: item.file.type }" size="sm" />
          <div class="min-w-0 flex-1">
            <p class="truncate text-sm"><bdi>{{ item.name }}</bdi></p>
            <p class="text-xs text-(--ui-text-muted)">
              <template v-if="item.state === 'failed'"><span class="text-(--ui-error)">{{ item.error }}</span></template>
              <template v-else-if="item.state === 'done'">{{ f.bytes(item.file.size) }} · {{ item.duplicate ? $t('lens.upload.duplicate') : $t('drive.upload.done') }}</template>
              <template v-else-if="item.state === 'skipped'">{{ $t('drive.upload.skipped') }}</template>
              <template v-else-if="item.state === 'cancelled'">{{ $t('drive.upload.cancelled') }}</template>
              <template v-else>{{ f.bytes(item.sent) }} / {{ f.bytes(item.file.size) }}<span v-if="item.state === 'paused'"> · {{ $t('drive.upload.paused') }}</span></template>
            </p>
          </div>
          <UButton v-if="item.state === 'uploading'" icon="i-lucide-pause" size="xs" color="neutral" variant="ghost" :aria-label="$t('drive.upload.pause')" @click="uploads.pause(item)" />
          <UButton v-if="item.state === 'paused' || item.state === 'failed'" :icon="item.state === 'failed' ? 'i-lucide-rotate-ccw' : 'i-lucide-play'" size="xs" color="neutral" variant="ghost" :aria-label="$t('drive.upload.resume')" @click="uploads.resume(item)" />
          <UButton v-if="['queued', 'uploading', 'paused', 'failed'].includes(item.state)" icon="i-lucide-x" size="xs" color="neutral" variant="ghost" :aria-label="$t('drive.upload.cancel')" @click="uploads.cancel(item)" />
          <UIcon v-if="item.state === 'done'" name="i-lucide-circle-check" class="size-4 text-(--ui-success)" />
        </div>
        <UProgress v-if="['uploading', 'paused'].includes(item.state)" :model-value="item.file.size ? Math.round((item.sent / item.file.size) * 100) : 0" size="xs" class="mt-2" />
      </li>
    </ul>
  </section>
</template>
