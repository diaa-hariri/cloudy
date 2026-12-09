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
        <template v-if="usedPercent !== null">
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
