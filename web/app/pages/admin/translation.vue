<script setup lang="ts">
import { useIntervalFn } from '@vueuse/core'
import type { AdminTranslation } from '~/utils/types'

// Translation of what people write (D-216): on/off and pause, the queue, the service with its model and memory, and
// the few settings that matter on a small server. Counts and durations only: no text is ever shown here.
definePageMeta({ layout: 'app', middleware: 'admin' })
const { t } = useI18n()
useHead({ title: () => t('admin.nav.translation') })
const api = useApi()
const f = useFormat()
const toast = useToast()
const errorText = useErrorText()
const { load: loadSession } = useSession()
const { data, error, needsTwoFactor, reload, loading } = useAdminData(() => api.get<AdminTranslation>('/admin/translation'))
useIntervalFn(() => document.visibilityState === 'visible' && !saving.value && reload(), 10_000)

const saving = ref(false)
const draft = reactive({ threads: 3, idle_unload: 300, daily: 0 })
watch(() => data.value?.settings, (s) => s && Object.assign(draft, { threads: s.threads, idle_unload: s.idle_unload, daily: s.daily }), { once: true })
async function save(body: Partial<AdminTranslation['settings']>) {
  saving.value = true
  try {
    data.value = await api.patch<AdminTranslation>('/admin/translation', body)
    if ('enabled' in body || 'everyone' in body) await loadSession()
    toast.add({ title: t('common.saved'), color: 'success' })
  } catch (e) {
    toast.add({ title: errorText(e), color: 'error' })
  } finally {
    saving.value = false
  }
}
async function retry() {
  try {
    const { queued } = await api.post<{ queued: number }>('/admin/translation/retry')
    toast.add({ title: t('admin.translation.retried', { count: queued }), color: 'success' })
    await reload()
  } catch (e) {
    toast.add({ title: errorText(e), color: 'error' })
  }
}
const s = computed(() => data.value?.settings)
const w = computed(() => data.value?.worker)
const pending = computed(() => (data.value ? data.value.counts.pending + data.value.counts.processing : 0))
const seconds = (ms?: number | null) => (ms == null ? '–' : t('admin.translation.seconds', { value: f.number(Math.round(ms / 100) / 10) }))
const bytes = (n?: number) => (n ? f.bytes(n) : '–')
const known = ['off', 'paused', 'storage', 'outdated', 'memory', 'transfers', 'media', 'load', 'limit']
const waiting = computed(() => (s.value?.enabled && !s.value.paused && w.value?.seen && w.value.waiting && known.includes(w.value.waiting) ? t(`admin.translation.waiting.${w.value.waiting}`) : null))
const states = ['pending', 'processing', 'done', 'failed', 'skipped'] as const
const card = 'rounded-xl bg-(--ui-bg) p-6 ring-1 ring-(--ui-border)'
</script>

<template>
  <AdminFrame :error="error" :needs-two-factor="needsTwoFactor">
    <template #toolbar>
      <div class="min-w-0 flex-1">
        <h1>{{ $t('admin.nav.translation') }}</h1>
        <p>{{ $t('admin.translation.subtitle') }}</p>
      </div>
      <UButton color="neutral" variant="ghost" icon="i-lucide-refresh-cw" :loading="loading" :aria-label="$t('admin.refresh')" @click="reload" />
    </template>
    <div v-if="!data" class="space-y-4"><USkeleton class="h-32" /><USkeleton class="h-64" /></div>
    <div v-else class="space-y-6">
      <section class="flex flex-wrap items-center gap-4 rounded-xl bg-(--ui-bg) p-5 ring-1 ring-(--ui-border)">
        <span class="grid size-12 shrink-0 place-items-center rounded-xl" :class="s!.enabled && !s!.paused ? 'bg-(--ui-primary)/10 text-(--ui-primary)' : 'bg-(--ui-bg-elevated) text-(--ui-text-muted)'"><UIcon name="i-lucide-languages" class="size-6" /></span>
        <div class="min-w-48 flex-1" role="status">
          <p class="font-semibold text-(--ui-text-highlighted)">{{ !s!.enabled ? $t('admin.translation.off') : s!.paused ? $t('admin.translation.paused') : pending ? $t('admin.translation.working', { count: f.number(pending) }) : $t('admin.translation.idle') }}</p>
          <p class="text-sm text-(--ui-text-muted)">{{ waiting ?? $t('admin.translation.people', { count: data.participants }) }}</p>
        </div>
        <USwitch :model-value="s!.enabled" :label="$t('admin.translation.enabled')" :disabled="saving" @update:model-value="(v: boolean) => save({ enabled: v })" />
        <UButton v-if="s!.enabled" :icon="s!.paused ? 'i-lucide-play' : 'i-lucide-pause'" color="neutral" variant="outline" :loading="saving" @click="save({ paused: !s!.paused })">{{ s!.paused ? $t('admin.translation.resume') : $t('admin.translation.pause') }}</UButton>
      </section>

      <div class="grid gap-6 xl:grid-cols-2">
        <section :class="card">
          <h2 class="font-semibold text-(--ui-text-highlighted)">{{ $t('admin.translation.texts') }}</h2>
          <dl class="mt-3 divide-y divide-(--ui-border) text-sm">
            <div v-for="x in states" :key="x" class="flex justify-between gap-4 py-2"><dt class="text-(--ui-text-muted)">{{ $t(`admin.translation.states.${x}`) }}</dt><dd class="tabular-nums" :class="x === 'failed' && data.counts[x] ? 'text-(--ui-error)' : ''">{{ f.number(data.counts[x]) }}</dd></div>
            <div class="flex justify-between gap-4 py-2"><dt class="text-(--ui-text-muted)">{{ $t('admin.translation.last') }}</dt><dd class="tabular-nums">{{ f.number(data.last_day.done) }}</dd></div>
            <div class="flex justify-between gap-4 py-2"><dt class="text-(--ui-text-muted)">{{ $t('admin.translation.average') }}</dt><dd class="tabular-nums">{{ seconds(data.last_day.average_ms) }}</dd></div>
            <div class="flex justify-between gap-4 py-2"><dt class="text-(--ui-text-muted)">{{ $t('admin.translation.longest') }}</dt><dd class="tabular-nums">{{ seconds(data.last_day.longest_ms) }}</dd></div>
          </dl>
          <template v-if="data.counts.failed">
            <ul class="mt-3 text-sm text-(--ui-text-muted)" :aria-label="$t('admin.translation.errors')"><li v-for="e in data.errors" :key="e.error ?? ''" class="flex justify-between gap-4 py-1"><code dir="ltr">{{ e.error ?? '–' }}</code><span class="tabular-nums">{{ f.number(e.count) }}</span></li></ul>
            <UButton class="mt-3" size="sm" color="neutral" variant="outline" icon="i-lucide-rotate-ccw" @click="retry">{{ $t('admin.translation.retry') }}</UButton>
          </template>
        </section>
        <section :class="card">
          <h2 class="flex items-center gap-2 font-semibold text-(--ui-text-highlighted)">{{ $t('admin.translation.worker') }}<UBadge :color="w!.seen ? 'success' : 'neutral'" variant="soft" size="sm">{{ w!.seen ? $t('admin.translation.online') : $t('admin.translation.offline') }}</UBadge></h2>
          <p v-if="w!.seen && !w!.model_ready" class="mt-3 rounded-lg bg-(--ui-bg-elevated) px-3 py-2 text-sm">{{ $t('admin.translation.notInstalled') }}</p>
          <dl class="mt-3 divide-y divide-(--ui-border) text-sm">
            <div class="flex justify-between gap-4 py-2"><dt class="text-(--ui-text-muted)">{{ $t('admin.translation.model') }}</dt><dd class="min-w-0 truncate" dir="ltr">{{ w!.model || '–' }}</dd></div>
            <div class="flex justify-between gap-4 py-2"><dt class="text-(--ui-text-muted)">{{ $t('admin.translation.engine') }}</dt><dd dir="ltr">{{ w!.engine || '–' }}</dd></div>
            <div class="flex justify-between gap-4 py-2"><dt class="text-(--ui-text-muted)">{{ $t('admin.translation.state') }}</dt><dd>{{ w!.seen && w!.loaded ? $t('admin.translation.loaded') : $t('admin.translation.unloaded') }}</dd></div>
            <div class="flex justify-between gap-4 py-2"><dt class="text-(--ui-text-muted)">{{ $t('admin.translation.memory') }}</dt><dd class="tabular-nums">{{ bytes(w!.rss) }} <span v-if="w!.peak_rss" class="text-(--ui-text-muted)">/ {{ $t('admin.translation.peak', { value: bytes(w!.peak_rss) }) }}</span></dd></div>
            <div class="flex justify-between gap-4 py-2"><dt class="text-(--ui-text-muted)">{{ $t('admin.translation.free') }}</dt><dd class="tabular-nums">{{ bytes(w!.available_memory) }}</dd></div>
            <div class="flex justify-between gap-4 py-2"><dt class="text-(--ui-text-muted)">{{ $t('admin.translation.size') }}</dt><dd class="tabular-nums">{{ bytes(w!.model_bytes) }}</dd></div>
            <div class="flex justify-between gap-4 py-2"><dt class="text-(--ui-text-muted)">{{ $t('admin.translation.loadTime') }}</dt><dd class="tabular-nums">{{ seconds(w!.load_ms) }}</dd></div>
          </dl>
        </section>
      </div>

      <section :class="card">
        <h2 class="font-semibold text-(--ui-text-highlighted)">{{ $t('admin.translation.settings') }}</h2>
        <div class="mt-4 grid gap-6 md:grid-cols-2">
          <USwitch :model-value="s!.everyone" :label="$t('admin.translation.everyone')" :description="$t('admin.translation.everyoneHint')" :disabled="saving" @update:model-value="(v: boolean) => save({ everyone: v })" />
          <USwitch :model-value="s!.history" :label="$t('admin.translation.history')" :description="$t('admin.translation.historyHint')" :disabled="saving" @update:model-value="(v: boolean) => save({ history: v })" />
          <UFormField :label="$t('admin.translation.threads')" :help="$t('admin.translation.threadsHelp')"><UInputNumber v-model="draft.threads" :min="1" :max="16" class="w-full" /></UFormField>
          <UFormField :label="$t('admin.translation.idleUnload')" :help="$t('admin.translation.idleHelp')"><UInputNumber v-model="draft.idle_unload" :min="30" :max="3600" :step="30" class="w-full" /></UFormField>
          <UFormField :label="$t('admin.translation.daily')" :help="$t('admin.translation.dailyHelp')"><UInputNumber v-model="draft.daily" :min="0" :max="100000" :step="100" class="w-full" /></UFormField>
        </div>
        <div class="mt-5 flex justify-end"><UButton icon="i-lucide-save" :loading="saving" @click="save({ ...draft })">{{ $t('common.save') }}</UButton></div>
        <p class="mt-4 flex items-start gap-1.5 text-[13px] text-(--ui-text-muted)"><UIcon name="i-lucide-shield-check" class="mt-0.5 size-3.5 shrink-0" />{{ $t('admin.translation.privacy') }}</p>
      </section>
    </div>
  </AdminFrame>
</template>
