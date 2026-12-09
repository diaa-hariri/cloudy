<script setup lang="ts">
// Uploads in progress and recent failures (no file names: administration sees who, how much and why).
definePageMeta({ layout: 'app', middleware: 'admin' })
const { t } = useI18n()
useHead({ title: () => t('admin.nav.transfers') })
const api = useApi()
const f = useFormat()
const toast = useToast()
const errorText = useErrorText()

type Upload = { id: string; user: string; user_name: string; app: string; content_type: string | null; size: number; state: string; opened_at: string | null; last_activity_at: string | null; creation: string; failure_reason?: string; modified?: string }
type Data = { active: Upload[]; recent_failures: Upload[]; last_day: Record<string, { count: number; bytes: number }> }
const { data, error, needsTwoFactor, reload, loading } = useAdminData(() => api.get<Data>('/admin/transfers'))
let timer: ReturnType<typeof setInterval> | undefined
onMounted(() => (timer = setInterval(() => data.value?.active.length && document.visibilityState === 'visible' && reload(), 10_000)))
onBeforeUnmount(() => clearInterval(timer))

const cancelling = ref<Upload | null>(null)
async function cancel() {
  const u = cancelling.value!
  try {
    await api.post(`/admin/transfers/${u.id}/cancel`)
    toast.add({ title: t('admin.transfers.cancelled'), color: 'success' })
    cancelling.value = null
    await reload()
  } catch (e) {
    toast.add({ title: errorText(e), color: 'error' })
  }
}
const day = computed(() => {
  const d = data.value?.last_day ?? {}
  return {
    committed: d.committed?.count ?? 0,
    bytes: d.committed?.bytes ?? 0,
    failed: (d.failed?.count ?? 0) + (d.expired?.count ?? 0) + (d.cancelled?.count ?? 0),
  }
})
</script>

<template>
  <AdminFrame :error="error" :needs-two-factor="needsTwoFactor">
    <template #toolbar>
      <h1>{{ $t('admin.nav.transfers') }}</h1>
      <UButton class="ms-auto" color="neutral" variant="ghost" icon="i-lucide-refresh-cw" :loading="loading" :aria-label="$t('admin.refresh')" @click="reload" />
    </template>
    <div v-if="!data" class="space-y-4"><USkeleton class="h-24" /><USkeleton class="h-64" /></div>
    <div v-else class="space-y-6">
      <div class="grid gap-4 sm:grid-cols-3">
        <div class="rounded-xl bg-(--ui-bg) p-5 ring-1 ring-(--ui-border)"><p class="text-sm text-(--ui-text-muted)">{{ $t('admin.transfers.inProgress') }}</p><p class="mt-1 text-2xl font-semibold tabular-nums">{{ data.active.length }}</p></div>
        <div class="rounded-xl bg-(--ui-bg) p-5 ring-1 ring-(--ui-border)"><p class="text-sm text-(--ui-text-muted)">{{ $t('admin.transfers.completedDay') }}</p><p class="mt-1 text-2xl font-semibold tabular-nums">{{ day.committed }}</p><p class="text-xs text-(--ui-text-muted)">{{ f.bytes(day.bytes) }}</p></div>
        <div class="rounded-xl bg-(--ui-bg) p-5 ring-1 ring-(--ui-border)"><p class="text-sm text-(--ui-text-muted)">{{ $t('admin.transfers.failedDay') }}</p><p class="mt-1 text-2xl font-semibold tabular-nums" :class="day.failed ? 'text-(--ui-warning)' : ''">{{ day.failed }}</p></div>
      </div>

      <section class="rounded-xl bg-(--ui-bg) ring-1 ring-(--ui-border)">
        <h2 class="px-6 pt-5 pb-2 font-semibold text-(--ui-text-highlighted)">{{ $t('admin.transfers.inProgress') }}</h2>
        <p v-if="!data.active.length" class="px-6 pb-6 text-sm text-(--ui-text-muted)">{{ $t('admin.transfers.none') }}</p>
        <div v-else class="overflow-x-auto">
          <table class="w-full text-sm">
            <thead class="text-xs text-(--ui-text-muted)">
              <tr>
                <th class="px-6 py-2 text-start font-medium">{{ $t('admin.transfers.user') }}</th>
                <th class="px-3 py-2 text-start font-medium">{{ $t('admin.transfers.app') }}</th>
                <th class="px-3 py-2 text-end font-medium">{{ $t('admin.media.size') }}</th>
                <th class="px-3 py-2 text-start font-medium">{{ $t('admin.transfers.state') }}</th>
                <th class="px-3 py-2 text-start font-medium">{{ $t('admin.transfers.lastActivity') }}</th>
                <th class="px-6 py-2"><span class="sr-only">{{ $t('admin.transfers.cancel') }}</span></th>
              </tr>
            </thead>
            <tbody class="divide-y divide-(--ui-border)">
              <tr v-for="u in data.active" :key="u.id">
                <td class="px-6 py-2.5"><span class="font-medium">{{ u.user_name }}</span><span class="block text-xs text-(--ui-text-muted)">{{ u.user }}</span></td>
                <td class="px-3 py-2.5 capitalize">{{ u.app }}</td>
                <td class="px-3 py-2.5 text-end tabular-nums">{{ f.bytes(u.size) }}</td>
                <td class="px-3 py-2.5">{{ $t(`admin.transfers.states.${u.state}`, u.state) }}</td>
                <td class="px-3 py-2.5 whitespace-nowrap text-(--ui-text-muted)">{{ f.relative(u.last_activity_at || u.creation) }}</td>
                <td class="px-6 py-2.5 text-end"><UButton size="xs" color="neutral" variant="outline" @click="cancelling = u">{{ $t('admin.transfers.cancel') }}</UButton></td>
              </tr>
            </tbody>
          </table>
        </div>
      </section>

      <section class="rounded-xl bg-(--ui-bg) ring-1 ring-(--ui-border)">
        <h2 class="px-6 pt-5 pb-2 font-semibold text-(--ui-text-highlighted)">{{ $t('admin.transfers.failures') }}</h2>
        <p v-if="!data.recent_failures.length" class="px-6 pb-6 text-sm text-(--ui-text-muted)">{{ $t('admin.transfers.noFailures') }}</p>
        <div v-else class="overflow-x-auto">
          <table class="w-full text-sm">
            <thead class="text-xs text-(--ui-text-muted)">
              <tr>
                <th class="px-6 py-2 text-start font-medium">{{ $t('admin.transfers.user') }}</th>
                <th class="px-3 py-2 text-start font-medium">{{ $t('admin.transfers.app') }}</th>
                <th class="px-3 py-2 text-end font-medium">{{ $t('admin.media.size') }}</th>
                <th class="px-3 py-2 text-start font-medium">{{ $t('admin.transfers.state') }}</th>
                <th class="px-3 py-2 text-start font-medium">{{ $t('admin.transfers.reason') }}</th>
                <th class="px-6 py-2 text-start font-medium">{{ $t('admin.media.when') }}</th>
              </tr>
            </thead>
            <tbody class="divide-y divide-(--ui-border)">
              <tr v-for="u in data.recent_failures" :key="u.id">
                <td class="px-6 py-2.5">{{ u.user_name }}</td>
                <td class="px-3 py-2.5 capitalize">{{ u.app }}</td>
                <td class="px-3 py-2.5 text-end tabular-nums">{{ f.bytes(u.size) }}</td>
                <td class="px-3 py-2.5">{{ $t(`admin.transfers.states.${u.state}`, u.state) }}</td>
                <td class="px-3 py-2.5 font-mono text-xs text-(--ui-text-muted)">{{ u.failure_reason || '—' }}</td>
                <td class="px-6 py-2.5 whitespace-nowrap text-(--ui-text-muted)">{{ f.relative(u.modified || u.creation) }}</td>
              </tr>
            </tbody>
          </table>
        </div>
      </section>
    </div>
    <UModal :open="!!cancelling" :title="$t('admin.transfers.cancelTitle')" :description="$t('admin.transfers.cancelBody', { user: cancelling?.user_name ?? '', size: f.bytes(cancelling?.size ?? 0) })" @update:open="(v: boolean) => !v && (cancelling = null)">
      <template #footer>
        <div class="flex w-full justify-end gap-2">
          <UButton color="neutral" variant="ghost" @click="cancelling = null">{{ $t('common.cancel') }}</UButton>
          <UButton color="error" icon="i-lucide-circle-stop" @click="cancel">{{ $t('admin.transfers.cancel') }}</UButton>
        </div>
      </template>
    </UModal>
  </AdminFrame>
</template>
