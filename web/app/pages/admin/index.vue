<script setup lang="ts">
import type { AdminOverview, AdminStorage, AdminSystem, AdminUser, AuditEvent, Invitation, PlatformSettings } from '~/utils/types'

// Administration home (design 80-admin-vue-ensemble): accounts, what Lens and Drive hold, the volume, items
// added over two weeks, the services Cloudy relies on, host resources and recent activity. Every figure
// comes from the server; nothing is estimated.
definePageMeta({ layout: 'app', middleware: 'admin' })
const { t, te } = useI18n()
useHead({ title: () => t('nav.admin') })
const api = useApi()
const f = useFormat()

const { data, error, needsTwoFactor } = useAdminData(async () => {
  // The web service's own response time, measured from this browser on the cheapest endpoint.
  const t0 = performance.now()
  await api.get('/health/live')
  const latency = Math.round(performance.now() - t0)
  const [users, invitations, storage, settings, audit, overview, system] = await Promise.all([
    api.get<{ users: AdminUser[] }>('/admin/users?limit=200'),
    api.get<{ invitations: Invitation[] }>('/admin/invitations?status=pending&limit=200'),
    api.get<AdminStorage>('/admin/storage'),
    api.get<PlatformSettings>('/admin/settings'),
    api.get<{ events: AuditEvent[] }>('/admin/audit-events?limit=6'),
    api.get<AdminOverview>('/admin/overview'),
    api.get<AdminSystem>('/admin/system'),
  ])
  return { users: users.users, pending: invitations.invitations.length, storage, settings, events: audit.events, overview, system, latency, at: new Date().toISOString() }
})

const app = (id: string) => data.value?.overview.apps.find((a) => a.id === id)
const volume = computed(() => {
  const v = data.value?.storage.volume
  if (!v?.total_bytes || v.free_bytes == null) return null
  const used = v.total_bytes - v.free_bytes
  return { used, total: v.total_bytes, pct: Math.round((used / v.total_bytes) * 100) }
})

const stats = computed(() => {
  if (!data.value) return []
  const { users, pending } = data.value
  const week = (id: string) => t('admin.overview.thisWeek', { count: f.number(app(id)?.week ?? 0) })
  const rows = [
    { key: 'users', label: t('admin.overview.users'), value: f.number(users.length), hint: t('admin.overview.pendingInvites', pending), icon: 'i-lucide-users', tone: 'info', to: '/admin/users' },
    app('lens') && { key: 'lens', label: t('admin.overview.media'), value: f.number(app('lens')!.total), hint: week('lens'), icon: 'i-lucide-image', tone: 'err', to: '/admin/media' },
    app('drive') && { key: 'drive', label: t('admin.overview.files'), value: f.number(app('drive')!.total), hint: week('drive'), icon: 'i-lucide-file-text', tone: 'ok', to: '/admin/storage' },
    {
      key: 'storage',
      label: t('admin.overview.storage'),
      value: volume.value ? f.bytes(volume.value.used) : '—',
      hint: volume.value ? t('admin.overview.ofPct', { total: f.bytes(volume.value.total), pct: volume.value.pct }) : t('admin.storage.notReady'),
      icon: 'i-lucide-cloud',
      tone: 'vio',
      to: '/admin/storage',
    },
  ]
  return rows.filter((r): r is Exclude<typeof r, undefined | null | false> => !!r)
})

const uploads = computed(() => data.value?.overview.uploads ?? [])
const uploadTotal = computed(() => uploads.value.reduce((n, d) => n + d.count, 0))
const uploadMax = computed(() => Math.max(1, ...uploads.value.map((d) => d.count)))
const dayNumber = (iso: string) => Number(iso.slice(8, 10))
const dayLabel = (iso: string) => f.date(`${iso}T12:00:00`)

type State = 'ok' | 'busy' | 'down'
const services = computed(() => {
  const d = data.value
  if (!d) return []
  const s = d.overview.services
  const ml = Object.values(s.intelligence)
  const mlState: State = ml.every(Boolean) ? 'ok' : ml.some(Boolean) ? 'busy' : 'down'
  const queue = s.queue
  return [
    { key: 'web', name: t('admin.overview.services.web'), detail: t('admin.overview.services.latency', { ms: d.latency }), state: 'ok' as State },
    { key: 'db', name: t('admin.overview.services.database'), detail: `MariaDB · ${f.bytes(s.database.bytes)}`, state: (s.database.ok ? 'ok' : 'down') as State },
    { key: 'media', name: t('admin.overview.services.media'), detail: t('admin.overview.services.mediaHint'), state: (s.media.ok ? 'ok' : 'down') as State },
    { key: 'ml', name: t('admin.overview.services.ml'), detail: t('admin.overview.services.mlHint'), state: mlState, partial: mlState === 'busy' },
    {
      key: 'storage',
      name: t('admin.overview.services.storage'),
      detail: volume.value ? t('admin.overview.ofPct', { total: f.bytes(volume.value.total), pct: volume.value.pct }) : t('admin.storage.notReady'),
      state: (s.storage.ready ? 'ok' : 'down') as State,
    },
    {
      key: 'queue',
      name: t('admin.overview.services.queue'),
      detail: queue.failed ? t('admin.overview.services.queueFailed', { pending: queue.pending, failed: queue.failed }) : t('admin.overview.services.queueHint', queue.pending),
      state: (queue.pending ? 'busy' : 'ok') as State,
      idle: !queue.pending,
    },
  ]
})
const allOk = computed(() => services.value.every((s) => s.state === 'ok'))
const stateLabel = (s: { state: State; partial?: boolean; idle?: boolean }) =>
  s.state === 'down' ? t('admin.overview.state.down') : s.partial ? t('admin.overview.state.partial') : s.state === 'busy' ? t('admin.overview.state.busy') : s.idle ? t('admin.overview.state.idle') : t('admin.overview.state.ok')
const DOT: Record<State, string> = { ok: 'bg-(--fg-ok)', busy: 'bg-(--ui-warning)', down: 'bg-(--fg-err)' }
const TEXT: Record<State, string> = { ok: 'text-(--fg-ok)', busy: 'text-(--ui-warning)', down: 'text-(--fg-err)' }

const resources = computed(() => {
  const h = data.value?.system.host
  if (!h) return []
  const load = h.load[0] ?? 0
  const memUsed = h.memory.total - h.memory.available
  const disk = h.internal_disk.total - h.internal_disk.free
  return [
    { key: 'cpu', label: t('admin.overview.cpu'), value: `${Math.min(100, Math.round((load / Math.max(1, h.cpus)) * 100))} %`, pct: Math.min(100, (load / Math.max(1, h.cpus)) * 100), hint: t('admin.overview.cpuHint', { cpus: h.cpus, load: load.toFixed(2) }) },
    { key: 'mem', label: t('admin.overview.memory'), value: `${Math.round((memUsed / Math.max(1, h.memory.total)) * 100)} %`, pct: (memUsed / Math.max(1, h.memory.total)) * 100, hint: t('admin.system.usedOf', { used: f.bytes(memUsed), total: f.bytes(h.memory.total) }) },
    { key: 'disk', label: t('admin.system.internal'), value: `${Math.round((disk / Math.max(1, h.internal_disk.total)) * 100)} %`, pct: (disk / Math.max(1, h.internal_disk.total)) * 100, hint: t('admin.system.usedOf', { used: f.bytes(disk), total: f.bytes(h.internal_disk.total) }) },
  ]
})
const barTone = (pct: number) => (pct >= 90 ? 'bg-(--fg-err)' : pct >= 75 ? 'bg-(--ui-warning)' : 'bg-(--ui-primary)')

const uptime = computed(() => {
  const s = data.value?.overview.uptime_seconds
  if (s == null) return ''
  const days = Math.floor(s / 86400)
  return days ? t('admin.overview.upDays', days) : t('admin.overview.upHours', Math.max(1, Math.floor(s / 3600)))
})

// Recent activity in words: each known event has a sentence; unknown ones keep their technical name.
const ICONS: Record<string, string> = {
  auth: 'i-lucide-log-in', session: 'i-lucide-log-out', account: 'i-lucide-user-round', invitation: 'i-lucide-user-plus',
  registration: 'i-lucide-user-plus', admin: 'i-lucide-settings', device: 'i-lucide-smartphone', two_factor: 'i-lucide-shield-check',
  drive: 'i-lucide-folder', lens: 'i-lucide-image', storage: 'i-lucide-hard-drive', media: 'i-lucide-refresh-cw',
  share_link: 'i-lucide-link', oauth: 'i-lucide-key-round', ratelimit: 'i-lucide-gauge',
}
const eventKey = (e: AuditEvent) => `admin.events.${e.event.replace(/\./g, '_')}`
const eventText = (e: AuditEvent) => {
  const who = e.subject || e.actor || t('admin.overview.someone')
  return te(eventKey(e)) ? t(eventKey(e), { who }) : `${e.event} · ${who}`
}
const eventIcon = (e: AuditEvent) => ICONS[e.event.split('.')[0]!] ?? 'i-lucide-activity'
const eventTone = (e: AuditEvent) => (e.outcome === 'success' ? 'bg-(--tint-info) text-(--fg-info)' : 'bg-(--tint-err) text-(--fg-err)')
const TONES: Record<string, string> = {
  info: 'bg-(--tint-info) text-(--fg-info)', err: 'bg-(--tint-err) text-(--fg-err)', ok: 'bg-(--tint-ok) text-(--fg-ok)', vio: 'bg-(--tint-vio) text-(--fg-vio)',
}
const card = 'rounded-[20px] bg-(--ui-bg) shadow-[0_8px_24px_var(--cloudy-shadow)] ring-1 ring-(--ui-border)'
</script>

<template>
  <AdminFrame :error="error" :needs-two-factor="needsTwoFactor">
    <template #toolbar>
      <div class="me-auto min-w-0">
        <h1>{{ $t('admin.nav.overview') }}</h1>
        <p v-if="data">{{ data.settings.server_name }}<template v-if="uptime"> · {{ uptime }}</template></p>
      </div>
    </template>
    <template v-if="data" #actions>
      <span class="hidden items-center gap-2 text-sm text-(--ui-text-muted) md:flex">
        <span class="size-2 rounded-full" :class="allOk ? 'bg-(--fg-ok)' : 'bg-(--ui-warning)'" aria-hidden="true" />
        {{ allOk ? $t('admin.overview.allOk') : $t('admin.overview.someAttention') }}
      </span>
    </template>
    <div v-if="!data" class="grid gap-4 sm:grid-cols-2 xl:grid-cols-4">
      <USkeleton v-for="i in 4" :key="i" class="h-36 rounded-[20px]" />
    </div>
    <template v-else>
      <UAlert
        v-if="!data.storage.volume.ready"
        class="mb-5"
        color="warning"
        variant="subtle"
        icon="i-lucide-triangle-alert"
        :title="$t('admin.storage.notReady')"
        :description="$t(`admin.storage.reasons.${data.storage.volume.reason || 'unknown'}`, data.storage.volume.reason || '')"
      />
      <ul class="grid gap-4 sm:grid-cols-2 xl:grid-cols-4">
        <li v-for="s in stats" :key="s.key">
          <NuxtLink :to="s.to" :class="card" class="block p-5 transition hover:ring-(--ui-border-accented) focus-visible:outline-2 focus-visible:outline-(--ui-primary)">
            <span class="flex items-center gap-3 text-[15px] font-semibold text-(--ui-text-highlighted)">
              <span class="grid size-10 place-items-center rounded-xl" :class="TONES[s.tone]"><UIcon :name="s.icon" class="size-5" /></span>
              {{ s.label }}
            </span>
            <span class="mt-4 block text-[34px] leading-none font-semibold tracking-tight tabular-nums text-(--ui-text-highlighted)">{{ s.value }}</span>
            <span class="mt-3 block text-[13px] text-(--ui-text-muted)">{{ s.hint }}</span>
          </NuxtLink>
        </li>
      </ul>

      <div class="mt-5 grid gap-5 xl:grid-cols-[minmax(0,1fr)_minmax(0,0.6fr)]">
        <div class="grid min-w-0 content-start gap-5">
          <section :class="card" class="p-5" aria-labelledby="uploads-title">
            <h2 id="uploads-title" class="text-[17px] font-semibold text-(--ui-text-highlighted)">{{ $t('admin.overview.uploadsTitle', { days: uploads.length }) }}</h2>
            <p class="text-[13px] text-(--ui-text-muted)">{{ $t('admin.overview.uploadsTotal', uploadTotal) }}</p>
            <ol class="mt-5 grid h-40 grid-flow-col items-end gap-2" :aria-label="$t('admin.overview.uploadsTitle', { days: uploads.length })">
              <li v-for="(d, i) in uploads" :key="d.date" class="flex h-full min-w-0 flex-col items-center justify-end gap-2">
                <span class="sr-only">{{ dayLabel(d.date) }}: {{ $t('admin.overview.uploadsTotal', d.count) }}</span>
                <span
                  class="w-full rounded-md"
                  :class="i === uploads.length - 1 ? 'bg-cloudy-500' : 'bg-cloudy-100 dark:bg-cloudy-500/25'"
                  :style="{ height: `${Math.max(d.count ? 4 : 2, (d.count / uploadMax) * 100)}%` }"
                  :title="`${dayLabel(d.date)} · ${d.count}`"
                  aria-hidden="true"
                />
                <span class="text-[11px] tabular-nums text-(--ui-text-dimmed)" aria-hidden="true">{{ dayNumber(d.date) }}</span>
              </li>
            </ol>
          </section>

          <section :class="card" class="p-5" aria-labelledby="activity-title">
            <div class="flex items-center justify-between gap-3">
              <h2 id="activity-title" class="text-[17px] font-semibold text-(--ui-text-highlighted)">{{ $t('admin.overview.recent') }}</h2>
              <UButton to="/admin/audit" variant="link" color="neutral" trailing-icon="i-lucide-arrow-right" size="sm">{{ $t('admin.overview.allEvents') }}</UButton>
            </div>
            <ul class="mt-2 divide-y divide-(--ui-border)">
              <li v-for="e in data.events" :key="e.id" class="flex items-center gap-3 py-3 text-sm">
                <span class="grid size-8 shrink-0 place-items-center rounded-lg" :class="eventTone(e)"><UIcon :name="eventIcon(e)" class="size-4" /></span>
                <span class="min-w-0 truncate text-(--ui-text)">{{ eventText(e) }}</span>
                <span v-if="e.outcome !== 'success'" class="shrink-0"><AdminOutcome :outcome="e.outcome" /></span>
                <span class="ms-auto shrink-0 text-xs text-(--ui-text-dimmed)">{{ f.relative(e.at) }}</span>
              </li>
              <li v-if="!data.events.length" class="py-6 text-center text-sm text-(--ui-text-muted)">{{ $t('admin.overview.noActivity') }}</li>
            </ul>
          </section>
        </div>

        <div class="grid min-w-0 content-start gap-5">
          <section :class="card" class="p-5" aria-labelledby="services-title">
            <h2 id="services-title" class="text-[17px] font-semibold text-(--ui-text-highlighted)">{{ $t('admin.overview.servicesTitle') }}</h2>
            <ul class="mt-2 divide-y divide-(--ui-border)">
              <li v-for="s in services" :key="s.key" class="flex items-center gap-3 py-3">
                <span class="size-2.5 shrink-0 rounded-full" :class="DOT[s.state]" aria-hidden="true" />
                <span class="min-w-0">
                  <span class="block text-sm font-semibold text-(--ui-text-highlighted)">{{ s.name }}</span>
                  <span class="block truncate text-xs text-(--ui-text-muted)">{{ s.detail }}</span>
                </span>
                <span class="ms-auto shrink-0 text-xs font-semibold" :class="TEXT[s.state]">{{ stateLabel(s) }}</span>
              </li>
            </ul>
          </section>

          <section :class="card" class="p-5" aria-labelledby="resources-title">
            <h2 id="resources-title" class="text-[17px] font-semibold text-(--ui-text-highlighted)">{{ $t('admin.overview.resources') }}</h2>
            <p class="text-[13px] text-(--ui-text-muted)">{{ $t('admin.overview.measured', { when: f.relative(data.at) }) }}</p>
            <ul class="mt-4 space-y-4">
              <li v-for="r in resources" :key="r.key">
                <div class="flex items-baseline justify-between text-sm">
                  <span class="font-medium text-(--ui-text)">{{ r.label }}</span>
                  <span class="font-semibold tabular-nums text-(--ui-text-highlighted)">{{ r.value }}</span>
                </div>
                <div class="mt-1.5 h-1.5 overflow-hidden rounded-full bg-(--ui-bg-accented)" role="presentation">
                  <div class="h-full rounded-full" :class="barTone(r.pct)" :style="{ width: `${Math.max(2, r.pct)}%` }" />
                </div>
                <p class="mt-1 text-xs text-(--ui-text-dimmed)">{{ r.hint }}</p>
              </li>
            </ul>
            <UButton to="/admin/system" class="mt-4" variant="soft" color="neutral" block>{{ $t('admin.nav.system') }}</UButton>
          </section>
        </div>
      </div>
    </template>
  </AdminFrame>
</template>
