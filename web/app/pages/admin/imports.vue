<script setup lang="ts">
import type { AdminUser } from '~/utils/types'

// Library imports into Lens (Immich snapshots, read-only): start, follow, pause, resume, cancel, history.
definePageMeta({ layout: 'app', middleware: 'admin' })
const { t } = useI18n()
useHead({ title: () => t('admin.nav.imports') })
const api = useApi()
const f = useFormat()
const toast = useToast()
const errorText = useErrorText()

type Snapshot = { id: string; account_name: string | null; account_email: string | null; items: number; bytes: number; albums: number; live: number; created_at: string }
type Job = {
  id: string; user: string; user_name: string; snapshot: string; source: string; state: string; control: string | null
  total: number; processed: number; imported: number; duplicate: number; done_before: number; skipped: number; failed: number
  albums: number; live_linked: number; verified: number; mismatched: number; bytes: number
  created_at: string; started_at: string | null; finished_at: string | null; heartbeat_at: string | null; last_error: string | null
}
type Data = { snapshots: Snapshot[]; importer_seen_at: string | null; jobs: Job[] }
const { data, error, needsTwoFactor, reload, loading } = useAdminData(() => api.get<Data>('/admin/lens/imports'))
const active = computed(() => data.value?.jobs.filter((j) => ['queued', 'running', 'paused'].includes(j.state)) ?? [])
let timer: ReturnType<typeof setInterval> | undefined
onMounted(() => (timer = setInterval(() => document.visibilityState === 'visible' && active.value.length && reload(), 3000)))
onBeforeUnmount(() => clearInterval(timer))

const starting = ref<Snapshot | null>(null)
const users = ref<AdminUser[]>([])
const target = ref('')
async function openStart(s: Snapshot) {
  starting.value = s
  target.value = ''
  users.value = (await api.get<{ users: AdminUser[] }>('/admin/users?limit=200')).users.filter((u) => u.enabled && u.apps.lens)
}
async function start() {
  try {
    await api.post('/admin/lens/imports', { snapshot: starting.value!.id, user: target.value })
    toast.add({ title: t('admin.imports.queued'), color: 'success' })
    starting.value = null
    await reload()
  } catch (e) {
    toast.add({ title: errorText(e), color: 'error' })
  }
}
async function control(job: Job, action: 'pause' | 'resume' | 'cancel') {
  try {
    await api.post(`/admin/lens/imports/${job.id}/${action}`)
    await reload()
  } catch (e) {
    toast.add({ title: errorText(e), color: 'error' })
  }
}
const errorsOf = ref<{ job: Job; errors: { source: string; error: string }[] } | null>(null)
async function showErrors(job: Job) {
  errorsOf.value = { job, errors: (await api.get<{ errors: { source: string; error: string }[] }>(`/admin/lens/imports/${job.id}/errors`)).errors }
}
const pct = (j: Job) => (j.total ? Math.min(100, Math.round((j.processed / j.total) * 100)) : 0)
const stateColor = (s: string) => (({ completed: 'success', failed: 'error', running: 'primary', paused: 'warning', queued: 'neutral', cancelled: 'neutral' }) as const)[s as 'queued'] ?? 'neutral'
const userItems = computed(() => users.value.map((u) => ({ label: `${u.full_name} · ${u.email}`, value: u.email })))
</script>

<template>
  <AdminFrame :error="error" :needs-two-factor="needsTwoFactor">
    <template #toolbar>
      <h1>{{ $t('admin.nav.imports') }}</h1>
      <UButton class="ms-auto" color="neutral" variant="ghost" icon="i-lucide-refresh-cw" :loading="loading" :aria-label="$t('admin.refresh')" @click="reload" />
    </template>
    <div v-if="!data" class="space-y-4"><USkeleton class="h-32" /><USkeleton class="h-48" /></div>
    <div v-else class="space-y-6">
      <section class="rounded-xl bg-(--ui-bg) p-6 ring-1 ring-(--ui-border)">
        <h2 class="font-semibold text-(--ui-text-highlighted)">{{ $t('admin.imports.snapshots') }}</h2>
        <p class="mt-1 max-w-3xl text-sm text-(--ui-text-muted)">{{ $t('admin.imports.snapshotsHelp') }}</p>
        <code class="mt-2 inline-block rounded bg-(--ui-bg-elevated) px-2 py-1 font-mono text-xs">./cloudy.sh lens-import-prepare &lt;{{ $t('admin.imports.immichEmail') }}&gt; &lt;library&gt; --manifest &lt;file&gt;</code>
        <p v-if="!data.importer_seen_at" class="mt-3 text-sm text-(--ui-warning)">{{ $t('admin.imports.importerSilent') }}</p>
        <p v-else-if="!data.snapshots.length" class="mt-3 text-sm text-(--ui-text-muted)">{{ $t('admin.imports.noSnapshots') }}</p>
        <ul v-else class="mt-4 divide-y divide-(--ui-border)">
          <li v-for="s in data.snapshots" :key="s.id" class="flex flex-wrap items-center gap-3 py-3">
            <UIcon name="i-lucide-images" class="size-5 shrink-0 text-(--ui-text-muted)" />
            <div class="min-w-0 flex-1">
              <p class="truncate text-sm font-medium text-(--ui-text-highlighted)">Immich · {{ s.account_name || '—' }} <span class="font-normal text-(--ui-text-muted)">{{ s.account_email }}</span></p>
              <p class="text-xs text-(--ui-text-muted)">{{ $t('admin.imports.snapshotLine', { items: s.items, size: f.bytes(s.bytes), albums: s.albums, live: s.live }) }} · {{ f.relative(s.created_at) }}</p>
            </div>
            <UButton size="sm" icon="i-lucide-download" @click="openStart(s)">{{ $t('admin.imports.start') }}</UButton>
          </li>
        </ul>
      </section>

      <section class="rounded-xl bg-(--ui-bg) ring-1 ring-(--ui-border)">
        <h2 class="px-6 pt-5 pb-2 font-semibold text-(--ui-text-highlighted)">{{ $t('admin.imports.history') }}</h2>
        <p v-if="!data.jobs.length" class="px-6 pb-6 text-sm text-(--ui-text-muted)">{{ $t('admin.imports.none') }}</p>
        <ul v-else class="divide-y divide-(--ui-border)">
          <li v-for="j in data.jobs" :key="j.id" class="px-6 py-4">
            <div class="flex flex-wrap items-center gap-2">
              <p class="me-auto text-sm font-medium text-(--ui-text-highlighted)">{{ j.source }} → {{ j.user_name }}</p>
              <UBadge :color="stateColor(j.state)" variant="subtle">{{ $t(`admin.imports.states.${j.state}`) }}</UBadge>
              <UButton v-if="j.state === 'running' || j.state === 'queued'" size="xs" color="neutral" variant="outline" icon="i-lucide-pause" :disabled="j.control === 'pause'" @click="control(j, 'pause')">{{ $t('admin.imports.pause') }}</UButton>
              <UButton v-if="['paused', 'failed', 'cancelled'].includes(j.state)" size="xs" color="neutral" variant="outline" icon="i-lucide-play" @click="control(j, 'resume')">{{ $t('admin.imports.resume') }}</UButton>
              <UButton v-if="['queued', 'running', 'paused'].includes(j.state)" size="xs" color="error" variant="ghost" :disabled="j.control === 'cancel'" @click="control(j, 'cancel')">{{ $t('admin.imports.cancel') }}</UButton>
            </div>
            <UProgress v-if="j.state !== 'queued'" :model-value="pct(j)" size="sm" class="mt-3" :color="j.state === 'failed' ? 'error' : 'primary'" />
            <dl class="mt-2 flex flex-wrap gap-x-5 gap-y-1 text-xs text-(--ui-text-muted)">
              <div><dt class="inline">{{ $t('admin.imports.c.processed') }}</dt> <dd class="inline tabular-nums text-(--ui-text)">{{ j.processed }} / {{ j.total }}</dd></div>
              <div><dt class="inline">{{ $t('admin.imports.c.imported') }}</dt> <dd class="inline tabular-nums text-(--ui-text)">{{ j.imported }} ({{ f.bytes(j.bytes) }})</dd></div>
              <div><dt class="inline">{{ $t('admin.imports.c.duplicate') }}</dt> <dd class="inline tabular-nums text-(--ui-text)">{{ j.duplicate }}</dd></div>
              <div><dt class="inline">{{ $t('admin.imports.c.done_before') }}</dt> <dd class="inline tabular-nums text-(--ui-text)">{{ j.done_before }}</dd></div>
              <div v-if="j.failed"><dt class="inline">{{ $t('admin.imports.c.failed') }}</dt> <dd class="inline tabular-nums text-(--ui-error)">{{ j.failed }}</dd></div>
              <div v-if="j.skipped"><dt class="inline">{{ $t('admin.imports.c.skipped') }}</dt> <dd class="inline tabular-nums text-(--ui-text)">{{ j.skipped }}</dd></div>
              <div v-if="j.state === 'completed' || j.verified"><dt class="inline">{{ $t('admin.imports.c.verified') }}</dt> <dd class="inline tabular-nums text-(--ui-text)">{{ j.verified }}<template v-if="j.mismatched"> · <span class="text-(--ui-error)">{{ j.mismatched }} {{ $t('admin.imports.c.mismatched') }}</span></template></dd></div>
            </dl>
            <p class="mt-1 flex flex-wrap gap-x-5 text-xs text-(--ui-text-muted)">
              <span v-if="j.albums || j.live_linked">{{ $t('admin.imports.c.linked', { albums: j.albums, live: j.live_linked }) }}</span>
              <span>{{ j.finished_at ? $t('admin.imports.finished', { when: f.relative(j.finished_at) }) : j.started_at ? $t('admin.imports.startedAt', { when: f.relative(j.started_at) }) : $t('admin.imports.waiting') }}</span>
            </p>
            <p v-if="j.last_error" class="mt-1 text-xs text-(--ui-error)">{{ j.last_error }}</p>
            <UButton v-if="j.failed || j.skipped" size="xs" color="neutral" variant="link" class="mt-1 px-0" @click="showErrors(j)">{{ $t('admin.imports.showErrors') }}</UButton>
          </li>
        </ul>
      </section>
    </div>

    <UModal :open="!!starting" :title="$t('admin.imports.startTitle')" :description="$t('admin.imports.startHelp')" @update:open="(v: boolean) => !v && (starting = null)">
      <template #body>
        <UFormField :label="$t('admin.imports.into')"><USelect v-model="target" :items="userItems" class="w-full" :placeholder="$t('admin.imports.choose')" /></UFormField>
        <p class="mt-3 text-xs text-(--ui-text-muted)">{{ $t('admin.imports.safety') }}</p>
      </template>
      <template #footer>
        <div class="flex w-full justify-end gap-2">
          <UButton color="neutral" variant="ghost" @click="starting = null">{{ $t('common.cancel') }}</UButton>
          <UButton icon="i-lucide-download" :disabled="!target" @click="start">{{ $t('admin.imports.start') }}</UButton>
        </div>
      </template>
    </UModal>
    <UModal :open="!!errorsOf" :title="$t('admin.imports.errorsTitle')" @update:open="(v: boolean) => !v && (errorsOf = null)">
      <template #body>
        <ul class="max-h-[60vh] divide-y divide-(--ui-border) overflow-auto text-xs">
          <li v-for="(e, i) in errorsOf?.errors" :key="i" class="py-2"><span class="font-mono text-(--ui-text-muted)">{{ e.source }}</span><br>{{ e.error }}</li>
        </ul>
      </template>
    </UModal>
  </AdminFrame>
</template>
