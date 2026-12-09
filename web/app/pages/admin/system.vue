<script setup lang="ts">
import type { AdminSystem } from '~/utils/types'

// Server: versions, host resources, database, background queues, integrity check and backup state.
definePageMeta({ layout: 'app', middleware: 'admin' })
const { t } = useI18n()
useHead({ title: () => t('admin.nav.system') })
const api = useApi()
const f = useFormat()

const { data, error, needsTwoFactor, reload, loading } = useAdminData(() => api.get<AdminSystem>('/admin/system'))
const pct = (used: number, total: number) => (total ? Math.round((used / total) * 100) : 0)
const memUsed = computed(() => (data.value ? data.value.host.memory.total - data.value.host.memory.available : 0))
const diskUsed = computed(() => (data.value ? data.value.host.internal_disk.total - data.value.host.internal_disk.free : 0))
const volUsed = computed(() => (data.value?.storage.total_bytes ? data.value.storage.total_bytes - (data.value.storage.free_bytes || 0) : 0))
</script>

<template>
  <AdminFrame :error="error" :needs-two-factor="needsTwoFactor">
    <template #toolbar>
      <h1>{{ $t('admin.nav.system') }}</h1>
      <UButton class="ms-auto" color="neutral" variant="ghost" icon="i-lucide-refresh-cw" :loading="loading" :aria-label="$t('admin.refresh')" @click="reload" />
    </template>
    <div v-if="!data" class="space-y-4"><USkeleton class="h-32" /><USkeleton class="h-48" /></div>
    <div v-else class="space-y-6">
      <UAlert
        :color="data.backup.independent ? 'success' : 'warning'"
        variant="subtle"
        icon="i-lucide-life-buoy"
        :title="data.backup.independent ? $t('admin.system.backupOk') : $t('admin.system.backupMissing')"
        :description="data.backup.independent ? '' : $t('admin.system.backupMissingBody')"
      />
      <div class="grid gap-6 lg:grid-cols-3">
        <section class="rounded-xl bg-(--ui-bg) p-6 ring-1 ring-(--ui-border)">
          <h2 class="flex items-center gap-2 font-semibold text-(--ui-text-highlighted)"><UIcon name="i-lucide-cpu" class="size-4" />{{ $t('admin.system.processor') }}</h2>
          <p class="mt-3 text-2xl font-semibold tabular-nums">{{ data.host.load[0] ?? '—' }}</p>
          <p class="text-xs text-(--ui-text-muted)">{{ $t('admin.system.load', { cpus: data.host.cpus, load: data.host.load.join(' · ') }) }}</p>
        </section>
        <section class="rounded-xl bg-(--ui-bg) p-6 ring-1 ring-(--ui-border)">
          <h2 class="flex items-center gap-2 font-semibold text-(--ui-text-highlighted)"><UIcon name="i-lucide-memory-stick" class="size-4" />{{ $t('admin.system.memory') }}</h2>
          <UProgress :model-value="pct(memUsed, data.host.memory.total)" class="mt-4" :color="pct(memUsed, data.host.memory.total) > 90 ? 'error' : 'primary'" />
          <p class="mt-2 text-xs text-(--ui-text-muted)">{{ $t('admin.system.usedOf', { used: f.bytes(memUsed), total: f.bytes(data.host.memory.total) }) }}</p>
        </section>
        <section class="rounded-xl bg-(--ui-bg) p-6 ring-1 ring-(--ui-border)">
          <h2 class="flex items-center gap-2 font-semibold text-(--ui-text-highlighted)"><UIcon name="i-lucide-hard-drive" class="size-4" />{{ $t('admin.system.disks') }}</h2>
          <p class="mt-3 text-xs text-(--ui-text-muted)">{{ $t('admin.system.internal') }}</p>
          <UProgress :model-value="pct(diskUsed, data.host.internal_disk.total)" size="sm" class="mt-1" :color="pct(diskUsed, data.host.internal_disk.total) > 90 ? 'error' : 'primary'" />
          <p class="mt-1 text-xs text-(--ui-text-muted)">{{ $t('admin.system.freeOf', { free: f.bytes(data.host.internal_disk.free), total: f.bytes(data.host.internal_disk.total) }) }}</p>
          <template v-if="data.storage.total_bytes">
            <p class="mt-3 text-xs text-(--ui-text-muted)">{{ $t('admin.system.storageVolume') }}</p>
            <UProgress :model-value="pct(volUsed, data.storage.total_bytes)" size="sm" class="mt-1" :color="pct(volUsed, data.storage.total_bytes) > 90 ? 'error' : 'primary'" />
            <p class="mt-1 text-xs text-(--ui-text-muted)">{{ $t('admin.system.freeOf', { free: f.bytes(data.storage.free_bytes), total: f.bytes(data.storage.total_bytes) }) }}</p>
          </template>
        </section>
      </div>
      <div class="grid gap-6 lg:grid-cols-2">
        <section class="rounded-xl bg-(--ui-bg) p-6 ring-1 ring-(--ui-border)">
          <h2 class="flex items-center gap-2 font-semibold text-(--ui-text-highlighted)"><UIcon name="i-lucide-shield-check" class="size-4" />{{ $t('admin.system.integrity') }}</h2>
          <template v-if="data.integrity">
            <p class="mt-3 flex items-center gap-2 text-sm">
              <UBadge :color="data.integrity.damaged || data.integrity.missing ? 'error' : 'success'" variant="subtle">
                {{ data.integrity.damaged || data.integrity.missing ? $t('admin.system.damaged', { count: data.integrity.damaged + data.integrity.missing }) : $t('admin.system.intact') }}
              </UBadge>
              <span class="text-(--ui-text-muted)">{{ f.relative(data.integrity.started_at) }}</span>
            </p>
            <p class="mt-2 text-xs text-(--ui-text-muted)">{{ $t('admin.system.scrubbed', { count: data.integrity.checked, bytes: f.bytes(data.integrity.bytes), seconds: Math.round(data.integrity.seconds) }) }}</p>
          </template>
          <p v-else class="mt-3 text-sm text-(--ui-text-muted)">{{ $t('admin.system.neverScrubbed') }}</p>
          <p class="mt-3 text-xs text-(--ui-text-dimmed)">{{ $t('admin.system.scrubHint') }}</p>
        </section>
        <section class="rounded-xl bg-(--ui-bg) p-6 ring-1 ring-(--ui-border)">
          <h2 class="flex items-center gap-2 font-semibold text-(--ui-text-highlighted)"><UIcon name="i-lucide-activity" class="size-4" />{{ $t('admin.system.activity') }}</h2>
          <dl class="mt-3 divide-y divide-(--ui-border) text-sm">
            <div class="flex justify-between py-2"><dt class="text-(--ui-text-muted)">{{ $t('admin.system.uploads') }}</dt><dd class="tabular-nums">{{ data.transfer.active_uploads }}</dd></div>
            <div class="flex justify-between py-2"><dt class="text-(--ui-text-muted)">{{ $t('admin.system.lastDay') }}</dt><dd class="tabular-nums">{{ f.bytes(data.transfer.bytes_last_day) }}</dd></div>
            <div class="flex justify-between py-2"><dt class="text-(--ui-text-muted)">{{ $t('admin.system.mediaWaiting') }}</dt><dd class="tabular-nums"><NuxtLink to="/admin/media" class="text-(--ui-primary) hover:underline">{{ data.media.pending }}</NuxtLink></dd></div>
            <div v-for="(n, q) in data.queues" :key="q" class="flex justify-between py-2"><dt class="text-(--ui-text-muted)">{{ $t('admin.system.queue', { name: q }) }}</dt><dd class="tabular-nums">{{ n ?? '—' }}</dd></div>
            <div class="flex justify-between py-2"><dt class="text-(--ui-text-muted)">{{ $t('admin.system.database') }}</dt><dd class="tabular-nums">{{ f.bytes(data.database_bytes) }}</dd></div>
          </dl>
        </section>
      </div>
      <section class="rounded-xl bg-(--ui-bg) p-6 ring-1 ring-(--ui-border)">
        <h2 class="font-semibold text-(--ui-text-highlighted)">{{ $t('admin.system.versions') }}</h2>
        <dl class="mt-3 grid gap-4 text-sm sm:grid-cols-3">
          <div v-for="(v, k) in data.versions" :key="k"><dt class="text-(--ui-text-muted) capitalize">{{ k }}</dt><dd class="font-mono">{{ v }}</dd></div>
        </dl>
        <p class="mt-4 text-xs text-(--ui-text-dimmed)">{{ $t('admin.system.serverTime', { time: data.host.time }) }}</p>
      </section>
    </div>
  </AdminFrame>
</template>
