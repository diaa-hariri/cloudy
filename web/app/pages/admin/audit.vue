<script setup lang="ts">
import type { AuditEvent } from '~/utils/types'

definePageMeta({ layout: 'app', middleware: 'admin' })
const { t } = useI18n()
useHead({ title: () => t('admin.nav.audit') })
const api = useApi()
const f = useFormat()
const errorText = useErrorText()

const filters = reactive({ event: '', actor: '', outcome: 'any' as 'any' | 'success' | 'failure' | 'denied' })
const outcomes = computed(() => (['any', 'success', 'failure', 'denied'] as const).map((o) => ({ label: o === 'any' ? t('admin.audit.anyOutcome') : t(`admin.audit.outcomes.${o}`), value: o })))
function params(before?: string | null) {
  const p = new URLSearchParams({ limit: '50' })
  if (filters.event.trim()) p.set('event', filters.event.trim())
  if (filters.actor.trim()) p.set('actor', filters.actor.trim())
  if (filters.outcome !== 'any') p.set('outcome', filters.outcome)
  if (before) p.set('before', before)
  return p
}
const next = ref<string | null>(null)
const { data, error, needsTwoFactor, reload } = useAdminData(async () => {
  const r = await api.get<{ events: AuditEvent[]; next_before: string | null }>('/admin/audit-events?' + params())
  next.value = r.events.length === 50 ? r.next_before : null
  return r.events
})
let timer: ReturnType<typeof setTimeout> | undefined
watch(filters, () => {
  clearTimeout(timer)
  timer = setTimeout(reload, 300)
})
const more = ref(false)
const moreError = ref('')
async function loadMore() {
  more.value = true
  try {
    const r = await api.get<{ events: AuditEvent[]; next_before: string | null }>('/admin/audit-events?' + params(next.value))
    data.value = [...(data.value || []), ...r.events]
    next.value = r.events.length === 50 ? r.next_before : null
  } catch (e) {
    moreError.value = errorText(e)
  } finally {
    more.value = false
  }
}
const expanded = ref<string | null>(null)
</script>

<template>
  <AdminFrame :error="error" :needs-two-factor="needsTwoFactor">
    <template #toolbar>
      <h1>{{ $t('admin.nav.audit') }}</h1>
    </template>
    <div class="mb-4 flex flex-wrap gap-2">
      <UInput v-model="filters.event" icon="i-lucide-filter" :placeholder="$t('admin.audit.event')" class="w-48" :aria-label="$t('admin.audit.event')" />
      <UInput v-model="filters.actor" icon="i-lucide-user" :placeholder="$t('admin.audit.actor')" class="w-56" :aria-label="$t('admin.audit.actor')" />
      <USelect v-model="filters.outcome" :items="outcomes" class="w-40" :aria-label="$t('admin.audit.outcome')" />
    </div>
    <p class="mb-3 text-xs text-(--ui-text-muted)">{{ $t('admin.audit.exactMatch') }}</p>
    <div v-if="!data" class="space-y-2"><USkeleton v-for="i in 6" :key="i" class="h-11" /></div>
    <p v-else-if="!data.length" class="py-16 text-center text-sm text-(--ui-text-muted)">{{ $t('admin.audit.none') }}</p>
    <div v-else class="overflow-x-auto rounded-xl ring-1 ring-(--ui-border)">
      <table class="w-full text-sm">
        <thead class="bg-(--ui-bg-muted) text-xs text-(--ui-text-muted)">
          <tr>
            <th class="w-8 px-3 py-2.5" />
            <th class="px-3 py-2.5 text-start font-medium">{{ $t('admin.audit.when') }}</th>
            <th class="px-3 py-2.5 text-start font-medium">{{ $t('admin.audit.event') }}</th>
            <th class="hidden px-3 py-2.5 text-start font-medium md:table-cell">{{ $t('admin.audit.actor') }}</th>
            <th class="hidden px-3 py-2.5 text-start font-medium md:table-cell">{{ $t('admin.audit.subject') }}</th>
            <th class="hidden px-3 py-2.5 text-start font-medium lg:table-cell">{{ $t('admin.audit.ip') }}</th>
          </tr>
        </thead>
        <tbody class="divide-y divide-(--ui-border) bg-(--ui-bg)">
          <template v-for="e in data" :key="e.id">
            <tr class="cursor-pointer hover:bg-(--ui-bg-elevated)/60" tabindex="0" :aria-expanded="expanded === e.id" @click="expanded = expanded === e.id ? null : e.id" @keydown.enter="expanded = expanded === e.id ? null : e.id">
              <td class="px-3 py-2.5"><AdminOutcome :outcome="e.outcome" /></td>
              <td class="whitespace-nowrap px-3 py-2.5 text-(--ui-text-muted)">{{ f.date(e.at) }}</td>
              <td class="px-3 py-2.5 font-mono text-xs">{{ e.event }}</td>
              <td class="hidden max-w-48 truncate px-3 py-2.5 text-(--ui-text-muted) md:table-cell">{{ e.actor || '—' }}</td>
              <td class="hidden max-w-48 truncate px-3 py-2.5 text-(--ui-text-muted) md:table-cell">{{ e.subject || '—' }}</td>
              <td class="hidden px-3 py-2.5 font-mono text-xs text-(--ui-text-muted) lg:table-cell">{{ e.ip || '—' }}</td>
            </tr>
            <tr v-if="expanded === e.id" class="bg-(--ui-bg-muted)/50">
              <td colspan="6" class="px-4 py-3">
                <dl class="grid gap-2 text-xs sm:grid-cols-2">
                  <div><dt class="text-(--ui-text-muted)">{{ $t('admin.audit.actor') }}</dt><dd>{{ e.actor || '—' }}</dd></div>
                  <div><dt class="text-(--ui-text-muted)">{{ $t('admin.audit.subject') }}</dt><dd>{{ e.subject || '—' }}</dd></div>
                  <div><dt class="text-(--ui-text-muted)">{{ $t('admin.audit.ip') }}</dt><dd class="font-mono">{{ e.ip || '—' }}</dd></div>
                  <div><dt class="text-(--ui-text-muted)">{{ $t('admin.audit.request') }}</dt><dd class="font-mono">{{ e.request_id || '—' }}</dd></div>
                  <div class="sm:col-span-2"><dt class="text-(--ui-text-muted)">{{ $t('admin.audit.agent') }}</dt><dd class="break-all">{{ e.user_agent || '—' }}</dd></div>
                  <div v-if="Object.keys(e.details).length" class="sm:col-span-2">
                    <dt class="text-(--ui-text-muted)">{{ $t('admin.audit.details') }}</dt>
                    <dd><pre class="mt-1 overflow-x-auto rounded-md bg-(--ui-bg) p-2 font-mono">{{ JSON.stringify(e.details, null, 2) }}</pre></dd>
                  </div>
                </dl>
              </td>
            </tr>
          </template>
        </tbody>
      </table>
    </div>
    <div v-if="next" class="mt-4 flex justify-center">
      <UButton color="neutral" variant="outline" :loading="more" @click="loadMore">{{ $t('admin.audit.more') }}</UButton>
    </div>
    <p v-if="moreError" class="mt-2 text-center text-sm text-(--ui-error)">{{ moreError }}</p>
  </AdminFrame>
</template>
