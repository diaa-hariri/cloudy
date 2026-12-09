<script setup lang="ts">
// Media processing: thumbnails and previews (derive), browser playback copies (play), hover previews
// (motion), failures, retries, and the workers with their job-contract compatibility.
definePageMeta({ layout: 'app', middleware: 'admin' })
const { t } = useI18n()
useHead({ title: () => t('admin.nav.media') })
const api = useApi()
const f = useFormat()
const toast = useToast()
const errorText = useErrorText()

import type { WorkerStatus } from '~/utils/types'

type Failed = { id: string; kind: string; content_type: string; size: number; error: string | null; attempts: number; play_attempts: number; task: 'derive' | 'play' | 'motion'; modified: string }
type Queue = { derive: Record<string, number>; playback: Record<string, number>; motion: Record<string, number>; meta?: Record<string, number>; tile?: Record<string, number>; workers: WorkerStatus[]; failed: Failed[]; last_processed_at: string | null }
const { data, error, needsTwoFactor, reload, loading } = useAdminData(() => api.get<Queue>('/admin/media'))

const waiting = computed(() => {
  const d = data.value
  if (!d) return 0
  return [d.derive, d.playback, d.motion, d.meta ?? {}, d.tile ?? {}].reduce((n, m) => n + (m.pending || 0) + (m.processing || 0), 0)
})
const outdated = computed(() => (data.value?.workers ?? []).filter((w) => w.status === 'outdated'))
let timer: ReturnType<typeof setInterval> | undefined
onMounted(() => (timer = setInterval(() => waiting.value && document.visibilityState === 'visible' && reload(), 10_000)))
onBeforeUnmount(() => clearInterval(timer))

const retrying = ref(false)
async function retry(ids?: string[]) {
  retrying.value = true
  try {
    const { count } = await api.post<{ count: number }>('/admin/media/retry', ids ? { ids } : {})
    toast.add({ title: t('admin.media.retried', { count }), color: 'success' })
    await reload()
  } catch (e) {
    toast.add({ title: errorText(e), color: 'error' })
  } finally {
    retrying.value = false
  }
}
const deriveStates = ['pending', 'processing', 'ready', 'failed']
const playStates = ['pending', 'processing', 'ready', 'original', 'skipped', 'failed']
const motionStates = ['pending', 'processing', 'ready', 'failed']
</script>

<template>
  <AdminFrame :error="error" :needs-two-factor="needsTwoFactor">
    <template #toolbar>
      <h1>{{ $t('admin.nav.media') }}</h1>
      <UButton class="ms-auto" color="neutral" variant="ghost" icon="i-lucide-refresh-cw" :loading="loading" :aria-label="$t('admin.refresh')" @click="reload" />
    </template>
    <div v-if="!data" class="space-y-4"><USkeleton class="h-32" /><USkeleton class="h-64" /></div>
    <div v-else class="space-y-6">
      <p class="text-sm text-(--ui-text-muted)">
        {{ waiting ? $t('admin.media.working', { count: waiting }) : $t('admin.media.idle') }}
        <template v-if="data.last_processed_at"> · {{ $t('admin.media.last', { when: f.relative(data.last_processed_at) }) }}</template>
      </p>
      <UAlert
        v-if="outdated.length"
        color="error"
        variant="subtle"
        icon="i-lucide-shield-alert"
        :title="$t('admin.media.outdatedTitle', { count: outdated.length })"
        :description="$t('admin.media.outdatedBody')"
      />
      <div class="grid gap-6 md:grid-cols-2 xl:grid-cols-3">
        <section class="rounded-xl bg-(--ui-bg) p-6 ring-1 ring-(--ui-border)">
          <h2 class="font-semibold text-(--ui-text-highlighted)">{{ $t('admin.media.derive') }}</h2>
          <p class="text-xs text-(--ui-text-muted)">{{ $t('admin.media.deriveHint') }}</p>
          <dl class="mt-3 divide-y divide-(--ui-border) text-sm">
            <div v-for="s in deriveStates" :key="s" class="flex justify-between py-2">
              <dt class="text-(--ui-text-muted)">{{ $t(`admin.media.states.${s}`) }}</dt>
              <dd class="tabular-nums" :class="s === 'failed' && data.derive[s] ? 'text-(--ui-error)' : ''">{{ data.derive[s] || 0 }}</dd>
            </div>
          </dl>
        </section>
        <section class="rounded-xl bg-(--ui-bg) p-6 ring-1 ring-(--ui-border)">
          <h2 class="font-semibold text-(--ui-text-highlighted)">{{ $t('admin.media.play') }}</h2>
          <p class="text-xs text-(--ui-text-muted)">{{ $t('admin.media.playHint') }}</p>
          <dl class="mt-3 divide-y divide-(--ui-border) text-sm">
            <div v-for="s in playStates" :key="s" class="flex justify-between py-2">
              <dt class="text-(--ui-text-muted)">{{ $t(`admin.media.playStates.${s}`) }}</dt>
              <dd class="tabular-nums" :class="s === 'failed' && data.playback[s] ? 'text-(--ui-error)' : ''">{{ data.playback[s] || 0 }}</dd>
            </div>
          </dl>
        </section>
        <section class="rounded-xl bg-(--ui-bg) p-6 ring-1 ring-(--ui-border)">
          <h2 class="font-semibold text-(--ui-text-highlighted)">{{ $t('admin.media.motion') }}</h2>
          <p class="text-xs text-(--ui-text-muted)">{{ $t('admin.media.motionHint') }}</p>
          <dl class="mt-3 divide-y divide-(--ui-border) text-sm">
            <div v-for="s in motionStates" :key="s" class="flex justify-between py-2">
              <dt class="text-(--ui-text-muted)">{{ $t(`admin.media.states.${s}`) }}</dt>
              <dd class="tabular-nums" :class="s === 'failed' && data.motion[s] ? 'text-(--ui-error)' : ''">{{ data.motion[s] || 0 }}</dd>
            </div>
          </dl>
        </section>
        <section class="rounded-xl bg-(--ui-bg) p-6 ring-1 ring-(--ui-border)">
          <h2 class="font-semibold text-(--ui-text-highlighted)">{{ $t('admin.media.tile') }}</h2>
          <p class="text-xs text-(--ui-text-muted)">{{ $t('admin.media.tileHint') }}</p>
          <dl class="mt-3 divide-y divide-(--ui-border) text-sm">
            <div v-for="s in motionStates" :key="s" class="flex justify-between py-2">
              <dt class="text-(--ui-text-muted)">{{ $t(`admin.media.states.${s}`) }}</dt>
              <dd class="tabular-nums" :class="s === 'failed' && data.tile?.[s] ? 'text-(--ui-error)' : ''">{{ data.tile?.[s] || 0 }}</dd>
            </div>
          </dl>
        </section>
        <section class="rounded-xl bg-(--ui-bg) p-6 ring-1 ring-(--ui-border)">
          <h2 class="font-semibold text-(--ui-text-highlighted)">{{ $t('admin.media.meta') }}</h2>
          <p class="text-xs text-(--ui-text-muted)">{{ $t('admin.media.metaHint') }}</p>
          <dl class="mt-3 divide-y divide-(--ui-border) text-sm">
            <div v-for="s in motionStates" :key="s" class="flex justify-between py-2">
              <dt class="text-(--ui-text-muted)">{{ $t(`admin.media.states.${s}`) }}</dt>
              <dd class="tabular-nums" :class="s === 'failed' && data.meta?.[s] ? 'text-(--ui-error)' : ''">{{ data.meta?.[s] || 0 }}</dd>
            </div>
          </dl>
        </section>
      </div>
      <section class="rounded-xl bg-(--ui-bg) p-6 ring-1 ring-(--ui-border)">
        <h2 class="font-semibold text-(--ui-text-highlighted)">{{ $t('admin.media.workers') }}</h2>
        <p class="text-xs text-(--ui-text-muted)">{{ $t('admin.media.workersHint') }}</p>
        <p v-if="!data.workers.length" class="mt-3 text-sm text-(--ui-text-muted)">{{ $t('admin.media.noWorkers') }}</p>
        <div v-else class="mt-3 overflow-x-auto">
          <table class="w-full text-sm">
            <thead class="text-xs text-(--ui-text-muted)">
              <tr>
                <th class="py-2 text-start font-medium">{{ $t('admin.media.worker') }}</th>
                <th class="px-3 py-2 text-start font-medium">{{ $t('admin.media.version') }}</th>
                <th class="px-3 py-2 text-start font-medium">{{ $t('admin.media.contract') }}</th>
                <th class="px-3 py-2 text-start font-medium">{{ $t('admin.media.tasksCol') }}</th>
                <th class="px-3 py-2 text-start font-medium">{{ $t('admin.media.state') }}</th>
                <th class="py-2 text-end font-medium">{{ $t('admin.media.seen') }}</th>
              </tr>
            </thead>
            <tbody class="divide-y divide-(--ui-border)">
              <tr v-for="w in data.workers" :key="`${w.family}:${w.worker}:${w.lane}`">
                <td class="py-2.5">{{ $t(`admin.media.families.${w.family}`) }}<span v-if="w.lane" class="text-(--ui-text-muted)"> · {{ w.lane }}</span></td>
                <td class="px-3 py-2.5 font-mono text-xs">{{ w.version || '–' }}</td>
                <td class="px-3 py-2.5 tabular-nums">{{ w.contract }} <span class="text-(--ui-text-dimmed)">/ {{ w.current }}</span></td>
                <td class="px-3 py-2.5 text-xs text-(--ui-text-muted)">{{ w.tasks.join(', ') || '–' }}</td>
                <td class="px-3 py-2.5">
                  <UBadge :color="w.status === 'outdated' ? 'error' : 'success'" variant="soft" size="sm">{{ $t(`admin.media.workerStates.${w.status}`) }}</UBadge>
                  <span v-if="w.unsupported" class="ms-2 text-xs text-(--ui-warning)">{{ $t('admin.media.refused', { count: w.unsupported }) }}</span>
                </td>
                <td class="py-2.5 text-end text-xs text-(--ui-text-muted) tabular-nums">{{ $t('admin.media.secondsAgo', { count: w.age }) }}</td>
              </tr>
            </tbody>
          </table>
        </div>
      </section>
      <section class="rounded-xl bg-(--ui-bg) ring-1 ring-(--ui-border)">
        <div class="flex flex-wrap items-center gap-3 p-6 pb-3">
          <h2 class="me-auto font-semibold text-(--ui-text-highlighted)">{{ $t('admin.media.failed', { count: data.failed.length }) }}</h2>
          <UButton v-if="data.failed.length" icon="i-lucide-rotate-ccw" :loading="retrying" @click="retry()">{{ $t('admin.media.retryAll') }}</UButton>
        </div>
        <p v-if="!data.failed.length" class="px-6 pb-6 text-sm text-(--ui-text-muted)">{{ $t('admin.media.noFailures') }}</p>
        <div v-else class="overflow-x-auto">
          <table class="w-full text-sm">
            <thead class="text-start text-xs text-(--ui-text-muted)">
              <tr>
                <th class="px-6 py-2 text-start font-medium">{{ $t('admin.media.task') }}</th>
                <th class="px-3 py-2 text-start font-medium">{{ $t('admin.media.type') }}</th>
                <th class="px-3 py-2 text-end font-medium">{{ $t('admin.media.size') }}</th>
                <th class="px-3 py-2 text-start font-medium">{{ $t('admin.media.error') }}</th>
                <th class="px-3 py-2 text-start font-medium">{{ $t('admin.media.when') }}</th>
                <th class="px-6 py-2"><span class="sr-only">{{ $t('admin.media.retry') }}</span></th>
              </tr>
            </thead>
            <tbody class="divide-y divide-(--ui-border)">
              <tr v-for="item in data.failed" :key="item.id + item.task">
                <td class="px-6 py-2.5">{{ $t(`admin.media.tasks.${item.task}`) }}</td>
                <td class="px-3 py-2.5 font-mono text-xs">{{ item.content_type }}</td>
                <td class="px-3 py-2.5 text-end tabular-nums">{{ f.bytes(item.size) }}</td>
                <td class="max-w-sm truncate px-3 py-2.5 text-(--ui-text-muted)" :title="item.error ?? ''">{{ item.error || '—' }}</td>
                <td class="px-3 py-2.5 whitespace-nowrap text-(--ui-text-muted)">{{ f.relative(item.modified) }}</td>
                <td class="px-6 py-2.5 text-end"><UButton size="xs" color="neutral" variant="outline" :disabled="retrying" @click="retry([item.id])">{{ $t('admin.media.retry') }}</UButton></td>
              </tr>
            </tbody>
          </table>
        </div>
      </section>
    </div>
  </AdminFrame>
</template>
