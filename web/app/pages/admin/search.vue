<script setup lang="ts">
import type { AdminClip } from '~/utils/types'

// Smart search: on/off and pause, the model, indexing progress per library, the worker's memory, CPU and
// query speed, failures with retry, the relevance threshold and re-indexing.
definePageMeta({ layout: 'app', middleware: 'admin' })
const { t } = useI18n()
useHead({ title: () => t('admin.nav.search') })
const api = useApi()
const f = useFormat()
const toast = useToast()
const errorText = useErrorText()
const { data, error, needsTwoFactor, reload, loading } = useAdminData(() => api.get<AdminClip>('/admin/lens/clip'))

const pending = computed(() => (data.value ? (data.value.states.pending || 0) + (data.value.states.processing || 0) + (data.value.states.new || 0) : 0))
const total = computed(() => (data.value ? Object.values(data.value.states).reduce((a, b) => a + b, 0) : 0))
const percent = computed(() => (total.value ? Math.round(((data.value?.states.done || 0) / total.value) * 100) : 0))
let timer: ReturnType<typeof setInterval> | undefined
onMounted(() => (timer = setInterval(() => document.visibilityState === 'visible' && reload(), 10_000)))
onBeforeUnmount(() => clearInterval(timer))

const draft = reactive({ max_distance: 0.93, batch: 8, threads: 2, idle_unload: 300 })
watch(
  () => data.value?.settings,
  (s) => s && Object.assign(draft, { max_distance: s.max_distance, batch: s.batch, threads: s.threads, idle_unload: s.idle_unload }),
  { immediate: true },
)
const saving = ref(false)
async function save(body: Partial<AdminClip['settings']>) {
  saving.value = true
  try {
    data.value = await api.patch<AdminClip>('/admin/lens/clip', body)
    toast.add({ title: t('common.saved'), color: 'success' })
  } catch (e) {
    toast.add({ title: errorText(e), color: 'error' })
  } finally {
    saving.value = false
  }
}
const confirm = ref<{ action: string; user?: string; title: string; body: string } | null>(null)
async function run(action: string, user?: string) {
  confirm.value = null
  try {
    const { count } = await api.post<{ count: number }>(`/admin/lens/clip/${action}`, user ? { user } : {})
    toast.add({ title: t(`admin.clip.done.${action}`, { count }), color: 'success' })
    await reload()
  } catch (e) {
    toast.add({ title: errorText(e), color: 'error' })
  }
}
const states = ['new', 'pending', 'processing', 'done', 'failed']
const w = computed(() => data.value?.worker)
const duration = (s?: number) => (s == null ? '–' : s < 3600 ? `${Math.round(s / 60)} min` : `${(s / 3600).toFixed(1)} h`)
</script>

<template>
  <AdminFrame :error="error" :needs-two-factor="needsTwoFactor">
    <template #toolbar>
      <h1>{{ $t('admin.nav.search') }}</h1>
      <UButton class="ms-auto" color="neutral" variant="ghost" icon="i-lucide-refresh-cw" :loading="loading" :aria-label="$t('admin.refresh')" @click="reload" />
    </template>
    <div v-if="!data" class="space-y-4"><USkeleton class="h-32" /><USkeleton class="h-64" /></div>
    <div v-else class="space-y-6">
      <section class="flex flex-wrap items-center gap-4 rounded-xl bg-(--ui-bg) p-5 ring-1 ring-(--ui-border)">
        <span class="grid size-12 place-items-center rounded-xl" :class="data.settings.enabled && !data.settings.paused ? 'bg-(--ui-primary)/10 text-(--ui-primary)' : 'bg-(--ui-bg-elevated) text-(--ui-text-muted)'">
          <UIcon name="i-lucide-sparkles" class="size-6" />
        </span>
        <div class="min-w-0 flex-1">
          <p class="font-semibold text-(--ui-text-highlighted)">
            {{ !data.settings.enabled ? $t('admin.clip.off') : data.settings.paused ? $t('admin.clip.paused') : pending ? $t('admin.clip.working', { count: pending }) : $t('admin.clip.idle') }}
          </p>
          <p class="text-sm text-(--ui-text-muted)">{{ $t('admin.clip.progress', { done: data.states.done || 0, total, rate: data.per_minute }) }}</p>
          <UProgress v-if="total" :model-value="percent" size="xs" class="mt-2 max-w-md" />
        </div>
        <USwitch :model-value="data.settings.enabled" :label="$t('admin.faces.enabled')" :disabled="saving" @update:model-value="(v: boolean) => save({ enabled: v })" />
        <UButton v-if="data.settings.enabled" :icon="data.settings.paused ? 'i-lucide-play' : 'i-lucide-pause'" color="neutral" variant="outline" :loading="saving" @click="save({ paused: !data.settings.paused })">
          {{ data.settings.paused ? $t('admin.faces.resume') : $t('admin.faces.pause') }}
        </UButton>
      </section>

      <div class="grid gap-6 xl:grid-cols-3">
        <section class="rounded-xl bg-(--ui-bg) p-6 ring-1 ring-(--ui-border)">
          <h2 class="font-semibold text-(--ui-text-highlighted)">{{ $t('admin.faces.queue') }}</h2>
          <dl class="mt-3 divide-y divide-(--ui-border) text-sm">
            <div v-for="s in states" :key="s" class="flex justify-between py-2">
              <dt class="text-(--ui-text-muted)">{{ $t(`admin.faces.states.${s}`) }}</dt>
              <dd class="tabular-nums" :class="s === 'failed' && data.states[s] ? 'text-(--ui-error)' : ''">{{ data.states[s] || 0 }}</dd>
            </div>
            <div class="flex justify-between py-2"><dt class="text-(--ui-text-muted)">{{ $t('admin.clip.indexSize') }}</dt><dd class="tabular-nums">{{ f.bytes(data.index_bytes) }}</dd></div>
          </dl>
          <div class="mt-4 flex flex-wrap gap-2">
            <UButton size="sm" color="neutral" variant="outline" icon="i-lucide-rotate-ccw" :disabled="!data.states.failed" @click="run('retry')">{{ $t('admin.faces.retry') }}</UButton>
            <UButton size="sm" color="neutral" variant="outline" icon="i-lucide-scan" @click="run('scan')">{{ $t('admin.clip.scan') }}</UButton>
          </div>
        </section>
        <section class="rounded-xl bg-(--ui-bg) p-6 ring-1 ring-(--ui-border)">
          <h2 class="flex items-center gap-2 font-semibold text-(--ui-text-highlighted)">
            {{ $t('admin.faces.worker') }}
            <UBadge :color="w?.online ? 'success' : 'neutral'" variant="soft" size="sm">{{ w?.online ? $t('admin.faces.online') : $t('admin.faces.offline') }}</UBadge>
          </h2>
          <dl class="mt-3 divide-y divide-(--ui-border) text-sm">
            <div class="flex justify-between py-2"><dt class="text-(--ui-text-muted)">{{ $t('admin.faces.memory') }}</dt><dd class="tabular-nums">{{ w?.rss ? f.bytes(w.rss) : '–' }} <span v-if="w?.peak_rss" class="text-(--ui-text-dimmed)">/ {{ $t('admin.faces.peak', { value: f.bytes(w.peak_rss) }) }}</span></dd></div>
            <div class="flex justify-between py-2"><dt class="text-(--ui-text-muted)">{{ $t('admin.faces.cpu') }}</dt><dd class="tabular-nums">{{ w?.cpu_seconds != null ? `${Math.round(w.cpu_seconds)} s` : '–' }}</dd></div>
            <div class="flex justify-between py-2"><dt class="text-(--ui-text-muted)">{{ $t('admin.clip.indexSpeed') }}</dt><dd class="tabular-nums">{{ w?.avg_ms ? `${w.avg_ms} ms` : '–' }}</dd></div>
            <div class="flex justify-between py-2"><dt class="text-(--ui-text-muted)">{{ $t('admin.clip.querySpeed') }}</dt><dd class="tabular-nums">{{ w?.query_avg_ms ? `${w.query_avg_ms} ms` : '–' }} <span class="text-(--ui-text-dimmed)">· {{ $t('admin.clip.queries', { count: w?.queries ?? 0 }) }}</span></dd></div>
            <div class="flex justify-between py-2"><dt class="text-(--ui-text-muted)">{{ $t('admin.faces.models') }}</dt><dd>{{ [w?.visual_loaded ? $t('admin.clip.visual') : '', w?.text_loaded ? $t('admin.clip.text') : ''].filter(Boolean).join(' · ') || $t('admin.faces.unloaded') }}</dd></div>
            <div class="flex justify-between py-2"><dt class="text-(--ui-text-muted)">{{ $t('admin.faces.uptime') }}</dt><dd class="tabular-nums">{{ duration(w?.uptime) }}</dd></div>
          </dl>
        </section>
        <section class="rounded-xl bg-(--ui-bg) p-6 ring-1 ring-(--ui-border)">
          <h2 class="font-semibold text-(--ui-text-highlighted)">{{ $t('admin.faces.model') }}</h2>
          <dl class="mt-3 space-y-2.5 text-sm">
            <div><dt class="text-xs text-(--ui-text-muted)">{{ $t('admin.clip.architecture') }}</dt><dd>{{ data.model.architecture }} · {{ data.model.embedding }}</dd></div>
            <div><dt class="text-xs text-(--ui-text-muted)">{{ $t('admin.clip.languages') }}</dt><dd>{{ data.model.languages }}</dd></div>
            <div><dt class="text-xs text-(--ui-text-muted)">{{ $t('admin.clip.index') }}</dt><dd>{{ data.model.index }}</dd></div>
            <div><dt class="text-xs text-(--ui-text-muted)">{{ $t('admin.faces.runtime') }}</dt><dd>{{ data.model.runtime }}</dd></div>
            <div><dt class="text-xs text-(--ui-text-muted)">{{ $t('admin.faces.licence') }}</dt><dd class="text-(--ui-text-muted)">{{ data.model.licence }}</dd></div>
          </dl>
          <p class="mt-3 flex items-start gap-1.5 text-xs text-(--ui-text-muted)"><UIcon name="i-lucide-shield-check" class="mt-0.5 size-3.5 shrink-0" />{{ $t('admin.clip.privacy') }}</p>
        </section>
      </div>

      <section class="rounded-xl bg-(--ui-bg) p-6 ring-1 ring-(--ui-border)">
        <h2 class="font-semibold text-(--ui-text-highlighted)">{{ $t('admin.faces.libraries') }}</h2>
        <div class="mt-3 overflow-x-auto">
          <table class="w-full text-sm">
            <thead class="text-start text-xs text-(--ui-text-muted)">
              <tr><th class="py-2 text-start font-medium">{{ $t('admin.faces.account') }}</th><th class="py-2 text-end font-medium">{{ $t('admin.clip.indexed') }}</th><th class="py-2" /></tr>
            </thead>
            <tbody class="divide-y divide-(--ui-border)">
              <tr v-for="l in data.libraries" :key="l.user">
                <td class="py-2.5">{{ l.user_name }}</td>
                <td class="py-2.5 text-end tabular-nums">{{ l.done }} / {{ l.total }}</td>
                <td class="py-2.5 text-end">
                  <UDropdownMenu
                    :items="[[
                      { label: $t('admin.clip.reindex'), icon: 'i-lucide-scan-search', onSelect: () => (confirm = { action: 'reset', user: l.user, title: $t('admin.clip.reindexTitle', { name: l.user_name }), body: $t('admin.clip.reindexBody') }) },
                    ]]"
                    :content="{ align: 'end' }"
                  >
                    <UButton icon="i-lucide-ellipsis" size="xs" color="neutral" variant="ghost" :aria-label="$t('admin.faces.libraryActions', { name: l.user_name })" />
                  </UDropdownMenu>
                </td>
              </tr>
            </tbody>
          </table>
        </div>
      </section>

      <section class="rounded-xl bg-(--ui-bg) p-6 ring-1 ring-(--ui-border)">
        <h2 class="font-semibold text-(--ui-text-highlighted)">{{ $t('admin.faces.settings') }}</h2>
        <div class="mt-4 grid gap-5 sm:grid-cols-2 xl:grid-cols-4">
          <UFormField :label="$t('admin.clip.maxDistance')" :help="$t('admin.clip.maxDistanceHelp')"><UInputNumber v-model="draft.max_distance" :min="0.5" :max="1.2" :step="0.01" :format-options="{ minimumFractionDigits: 2 }" class="w-full" /></UFormField>
          <UFormField :label="$t('admin.faces.threads')" :help="$t('admin.faces.threadsHelp')"><UInputNumber v-model="draft.threads" :min="1" :max="4" class="w-full" /></UFormField>
          <UFormField :label="$t('admin.faces.batch')" :help="$t('admin.faces.batchHelp')"><UInputNumber v-model="draft.batch" :min="1" :max="32" class="w-full" /></UFormField>
          <UFormField :label="$t('admin.faces.idleUnload')" :help="$t('admin.faces.idleUnloadHelp')"><UInputNumber v-model="draft.idle_unload" :min="30" :max="3600" :step="30" class="w-full" /></UFormField>
        </div>
        <div class="mt-5 flex justify-end"><UButton icon="i-lucide-save" :loading="saving" @click="save({ ...draft })">{{ $t('common.save') }}</UButton></div>
      </section>

      <AdminOcr />
      <AdminDuplicates />
      <section v-if="data.failed.length" class="rounded-xl bg-(--ui-bg) p-6 ring-1 ring-(--ui-border)">
        <h2 class="font-semibold text-(--ui-text-highlighted)">{{ $t('admin.faces.failures') }}</h2>
        <ul class="mt-3 divide-y divide-(--ui-border) text-sm">
          <li v-for="x in data.failed" :key="x.id" class="flex flex-wrap items-center gap-x-4 gap-y-1 py-2">
            <span class="font-mono text-xs text-(--ui-text-muted)">{{ x.id.slice(0, 8) }}</span>
            <span>{{ x.user_name }}</span>
            <span class="min-w-0 flex-1 truncate text-(--ui-text-muted)">{{ x.error }}</span>
            <span class="text-xs text-(--ui-text-dimmed)">{{ f.relative(x.modified) }}</span>
          </li>
        </ul>
      </section>
    </div>
    <UModal :open="!!confirm" :title="confirm?.title" :description="confirm?.body" @update:open="(v: boolean) => !v && (confirm = null)">
      <template #footer>
        <div class="flex w-full justify-end gap-2">
          <UButton color="neutral" variant="ghost" @click="confirm = null">{{ $t('common.cancel') }}</UButton>
          <UButton @click="run(confirm!.action, confirm!.user)">{{ $t('admin.faces.confirm') }}</UButton>
        </div>
      </template>
    </UModal>
  </AdminFrame>
</template>
