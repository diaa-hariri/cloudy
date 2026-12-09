<script setup lang="ts">
// Maintenance: garbage collection (pause during manual work on the storage disk) and stale uploads.
definePageMeta({ layout: 'app', middleware: 'admin' })
const { t } = useI18n()
useHead({ title: () => t('admin.nav.maintenance') })
const api = useApi()
const f = useFormat()
const toast = useToast()
const errorText = useErrorText()

type State = { gc: { paused_until: string | null; candidates: number; quarantined: number; releasing?: number; release_failed?: number }; uploads: { stale: number; idle_hours: number }; scheduler_enabled: boolean }
const { data, error, needsTwoFactor, reload, loading } = useAdminData(() => api.get<State>('/admin/maintenance'))
const minutes = ref(60)
const busy = ref(false)

async function gc(action: 'pause' | 'resume') {
  busy.value = true
  try {
    data.value = await api.post<State>('/admin/maintenance/gc', action === 'pause' ? { action, minutes: minutes.value } : { action })
    toast.add({ title: action === 'pause' ? t('admin.maintenance.gcPausedToast') : t('admin.maintenance.gcResumedToast'), color: 'success' })
  } catch (e) {
    toast.add({ title: errorText(e), color: 'error' })
  } finally {
    busy.value = false
  }
}
async function expire() {
  busy.value = true
  try {
    const { expired } = await api.post<{ expired: number }>('/admin/maintenance/expire-uploads')
    toast.add({ title: t('admin.maintenance.expired', { count: expired }), color: 'success' })
    await reload()
  } catch (e) {
    toast.add({ title: errorText(e), color: 'error' })
  } finally {
    busy.value = false
  }
}
const durations = computed(() => [15, 60, 240, 1440].map((m) => ({ label: m < 60 ? t('admin.maintenance.minutes', { n: m }) : t('admin.maintenance.hours', m / 60), value: m })))
</script>

<template>
  <AdminFrame :error="error" :needs-two-factor="needsTwoFactor">
    <template #toolbar>
      <h1>{{ $t('admin.nav.maintenance') }}</h1>
      <UButton class="ms-auto" color="neutral" variant="ghost" icon="i-lucide-refresh-cw" :loading="loading" :aria-label="$t('admin.refresh')" @click="reload" />
    </template>
    <div v-if="!data" class="space-y-4"><USkeleton class="h-40" /><USkeleton class="h-40" /></div>
    <div v-else class="grid gap-6 lg:grid-cols-2">
      <UAlert v-if="!data.scheduler_enabled" class="lg:col-span-2" color="warning" variant="subtle" icon="i-lucide-clock-alert" :title="$t('admin.maintenance.schedulerOff')" :description="$t('admin.maintenance.schedulerOffBody')" />
      <section class="rounded-xl bg-(--ui-bg) p-6 ring-1 ring-(--ui-border)">
        <div class="flex items-center gap-2">
          <h2 class="me-auto font-semibold text-(--ui-text-highlighted)">{{ $t('admin.maintenance.gc') }}</h2>
          <UBadge :color="data.gc.paused_until ? 'warning' : 'success'" variant="subtle">{{ data.gc.paused_until ? $t('admin.maintenance.paused') : $t('admin.maintenance.running') }}</UBadge>
        </div>
        <p class="mt-1 max-w-prose text-sm text-(--ui-text-muted)">{{ $t('admin.maintenance.gcHelp') }}</p>
        <dl class="mt-4 divide-y divide-(--ui-border) text-sm">
          <div class="flex justify-between py-2"><dt class="text-(--ui-text-muted)">{{ $t('admin.maintenance.candidates') }}</dt><dd class="tabular-nums">{{ data.gc.candidates }}</dd></div>
          <div class="flex justify-between py-2"><dt class="text-(--ui-text-muted)">{{ $t('admin.maintenance.quarantined') }}</dt><dd class="tabular-nums">{{ data.gc.quarantined }}</dd></div>
          <div class="flex justify-between py-2"><dt class="text-(--ui-text-muted)">{{ $t('admin.maintenance.releasing') }}</dt><dd class="tabular-nums">{{ data.gc.releasing ?? 0 }}</dd></div>
          <div v-if="data.gc.release_failed" class="flex justify-between py-2"><dt class="text-(--ui-warning)">{{ $t('admin.maintenance.releaseFailed') }}</dt><dd class="tabular-nums text-(--ui-warning)">{{ data.gc.release_failed }}</dd></div>
          <div v-if="data.gc.paused_until" class="flex justify-between py-2"><dt class="text-(--ui-text-muted)">{{ $t('admin.maintenance.pausedUntil') }}</dt><dd>{{ f.date(data.gc.paused_until) }}</dd></div>
        </dl>
        <div class="mt-4 flex flex-wrap items-center gap-2">
          <template v-if="!data.gc.paused_until">
            <USelect v-model="minutes" :items="durations" class="w-36" :aria-label="$t('admin.maintenance.duration')" />
            <UButton color="neutral" variant="outline" icon="i-lucide-pause" :loading="busy" @click="gc('pause')">{{ $t('admin.maintenance.pause') }}</UButton>
          </template>
          <UButton v-else icon="i-lucide-play" :loading="busy" @click="gc('resume')">{{ $t('admin.maintenance.resume') }}</UButton>
        </div>
      </section>
      <section class="rounded-xl bg-(--ui-bg) p-6 ring-1 ring-(--ui-border)">
        <h2 class="font-semibold text-(--ui-text-highlighted)">{{ $t('admin.maintenance.uploads') }}</h2>
        <p class="mt-1 max-w-prose text-sm text-(--ui-text-muted)">{{ $t('admin.maintenance.uploadsHelp', { hours: data.uploads.idle_hours }) }}</p>
        <p class="mt-4 text-2xl font-semibold tabular-nums">{{ data.uploads.stale }}</p>
        <p class="text-xs text-(--ui-text-muted)">{{ $t('admin.maintenance.stale') }}</p>
        <UButton class="mt-4" color="neutral" variant="outline" icon="i-lucide-timer-off" :loading="busy" :disabled="!data.uploads.stale" @click="expire">{{ $t('admin.maintenance.expireNow') }}</UButton>
      </section>
    </div>
  </AdminFrame>
</template>
