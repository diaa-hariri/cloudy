<script setup lang="ts">
import type { AdminStorage, AdminUser } from '~/utils/types'

definePageMeta({ layout: 'app', middleware: 'admin' })
const { t } = useI18n()
useHead({ title: () => t('admin.nav.storage') })
const api = useApi()
const f = useFormat()

const { data, error, needsTwoFactor, reload, loading } = useAdminData(async () => {
  const [storage, users] = await Promise.all([api.get<AdminStorage>('/admin/storage'), api.get<{ users: AdminUser[] }>('/admin/users?limit=200')])
  return { storage, users: [...users.users].sort((a, b) => b.used_bytes - a.used_bytes).slice(0, 10) }
})
const v = computed(() => data.value?.storage.volume)
const usedPercent = computed(() => (v.value?.total_bytes ? Math.round(((v.value.total_bytes - (v.value.free_bytes || 0)) / v.value.total_bytes) * 100) : null))
// Summary v2: the volume as the filesystem reports it, split into Cloudy's originals, other files on the same
// disk (previews, backups kept there, system files), space the filesystem keeps for itself, and what is free.
const sv = computed(() => data.value?.storage.server?.volumes[0] ?? null)
const parts = computed(() => {
  const x = sv.value
  if (!x?.total_bytes || x.used_bytes == null) return []
  return [
    { key: 'originals', label: t('admin.storage.originals'), sub: t('admin.storage.originalsSub'), bytes: x.originals_bytes, color: 'var(--ui-primary)' },
    { key: 'other', label: t('admin.storage.otherFiles'), sub: t('admin.storage.otherFilesSub'), bytes: x.other_bytes || 0, color: '#7A5CFF' },
    { key: 'fs', label: t('admin.storage.fsReserved'), sub: t('admin.storage.fsReservedSub'), bytes: x.fs_reserved_bytes || 0, color: 'var(--ui-border-accented)' },
    { key: 'free', label: t('admin.storage.available'), sub: t('admin.storage.availableSub', { floor: f.bytes(x.floor_bytes) }), bytes: x.available_bytes || 0, color: 'transparent' },
  ]
})
const states = ['committed', 'pending', 'gc_candidate', 'releasing', 'quarantining', 'quarantined', 'deleted']
</script>

<template>
  <AdminFrame :error="error" :needs-two-factor="needsTwoFactor">
    <template #toolbar>
      <h1>{{ $t('admin.nav.storage') }}</h1>
      <UButton class="ms-auto" color="neutral" variant="ghost" icon="i-lucide-refresh-cw" :loading="loading" :aria-label="$t('admin.refresh')" @click="reload" />
    </template>
    <div v-if="!data || !v" class="space-y-4"><USkeleton class="h-40" /><USkeleton class="h-40" /></div>
    <div v-else class="space-y-6">
      <section class="rounded-xl bg-(--ui-bg) p-6 ring-1 ring-(--ui-border)">
        <div class="flex flex-wrap items-center gap-3">
          <UIcon name="i-lucide-hard-drive" class="size-6 text-(--ui-text-muted)" />
          <h2 class="text-lg font-semibold text-(--ui-text-highlighted)">{{ $t('admin.storage.volume') }}</h2>
          <UBadge :color="v.ready ? 'success' : 'warning'" variant="subtle">{{ v.ready ? $t('admin.storage.ready') : $t('admin.storage.notReady') }}</UBadge>
          <UBadge v-if="v.ready && !v.writable" color="warning" variant="subtle">{{ $t('admin.storage.readOnly') }}</UBadge>
        </div>
        <p v-if="v.reason" class="mt-2 text-sm text-(--ui-warning)">{{ $t(`admin.storage.reasons.${v.reason}`, v.reason) }}</p>
        <template v-if="parts.length">
          <div class="mt-5 flex h-4 overflow-hidden rounded-lg bg-(--ui-bg-elevated)" role="img" :aria-label="parts.map((p) => `${p.label} ${f.bytes(p.bytes)}`).join(', ')">
            <span v-for="p in parts.filter((x) => x.bytes > 0 && x.key !== 'free')" :key="p.key" :title="p.label" :style="{ width: `${(p.bytes / sv!.total_bytes!) * 100}%`, background: p.color }" />
          </div>
          <p class="mt-2 text-sm text-(--ui-text-muted)">{{ $t('admin.storage.capacityLine', { used: f.bytes(sv!.used_bytes), total: f.bytes(sv!.total_bytes), free: f.bytes(sv!.available_bytes) }) }}</p>
          <dl class="mt-4 grid gap-3 text-sm sm:grid-cols-2">
            <div v-for="p in parts" :key="p.key" class="flex items-start gap-3 rounded-lg p-2">
              <span class="mt-1 size-3 shrink-0 rounded-[4px] ring-1 ring-(--ui-border)" :style="{ background: p.color }" aria-hidden="true" />
              <span class="min-w-0 flex-1"><dt class="font-medium text-(--ui-text-highlighted)">{{ p.label }}</dt><span class="block text-xs text-(--ui-text-dimmed)">{{ p.sub }}</span></span>
              <dd class="font-semibold tabular-nums">{{ f.bytes(p.bytes) }}</dd>
            </div>
          </dl>
          <p class="mt-3 text-xs text-(--ui-text-dimmed)">{{ $t('admin.storage.backupNote') }}</p>
        </template>
        <template v-else-if="usedPercent !== null">
          <UProgress :model-value="usedPercent" class="mt-5" :color="usedPercent > 90 ? 'error' : usedPercent > 75 ? 'warning' : 'primary'" />
          <p class="mt-2 text-sm text-(--ui-text-muted)">{{ $t('admin.storage.capacity', { free: f.bytes(v.free_bytes), total: f.bytes(v.total_bytes) }) }}</p>
        </template>
        <dl class="mt-5 grid gap-4 text-sm sm:grid-cols-2 lg:grid-cols-4">
          <div><dt class="text-(--ui-text-muted)">{{ $t('admin.storage.stored') }}</dt><dd class="text-base font-semibold tabular-nums">{{ f.bytes(data.storage.stored_bytes) }}</dd></div>
          <div><dt class="text-(--ui-text-muted)">{{ $t('admin.storage.reserved') }}</dt><dd class="text-base font-semibold tabular-nums">{{ f.bytes(data.storage.reserved_bytes) }}</dd></div>
          <div><dt class="text-(--ui-text-muted)">{{ $t('admin.storage.floor') }}</dt><dd class="text-base font-semibold tabular-nums">{{ f.bytes(v.floor_bytes) }}</dd></div>
          <div><dt class="text-(--ui-text-muted)">{{ $t('admin.storage.activeUploads') }}</dt><dd class="text-base font-semibold tabular-nums">{{ data.storage.active_uploads }}</dd></div>
        </dl>
        <p class="mt-4 text-xs text-(--ui-text-dimmed)">
          {{ $t('admin.storage.checked', { when: f.relative(v.checked_at) }) }} · <span class="font-mono">{{ v.storage_id }}</span>
        </p>
      </section>
      <div class="grid gap-6 lg:grid-cols-2">
        <section class="rounded-xl bg-(--ui-bg) p-6 ring-1 ring-(--ui-border)">
          <h2 class="font-semibold text-(--ui-text-highlighted)">{{ $t('admin.storage.objects') }}</h2>
          <dl class="mt-3 divide-y divide-(--ui-border) text-sm">
            <div v-for="s in states.filter((x) => data!.storage.blobs[x])" :key="s" class="flex justify-between py-2">
              <dt class="text-(--ui-text-muted)">{{ $t(`admin.storage.states.${s}`, s) }}</dt>
              <dd class="tabular-nums">{{ data.storage.blobs[s] }}</dd>
            </div>
            <p v-if="!Object.keys(data.storage.blobs).length" class="py-2 text-(--ui-text-muted)">{{ $t('admin.storage.empty') }}</p>
          </dl>
        </section>
        <section class="rounded-xl bg-(--ui-bg) p-6 ring-1 ring-(--ui-border)">
          <h2 class="font-semibold text-(--ui-text-highlighted)">{{ $t('admin.storage.topUsers') }}</h2>
          <ul class="mt-3 space-y-3 text-sm">
            <li v-for="u in data.users" :key="u.id">
              <div class="flex justify-between gap-3"><span class="truncate">{{ u.full_name }}</span><span class="tabular-nums text-(--ui-text-muted)">{{ f.bytes(u.used_bytes) }}</span></div>
              <UProgress v-if="u.quota_bytes" :model-value="Math.min(100, Math.round((u.used_bytes / u.quota_bytes) * 100))" size="xs" class="mt-1" />
            </li>
          </ul>
        </section>
      </div>
    </div>
  </AdminFrame>
</template>
