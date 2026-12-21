<script setup lang="ts">
// Administration › Agenda (D-201): whether administrators see every appointment, read-only. Off by default.
definePageMeta({ layout: 'app', middleware: 'admin' })
const { t } = useI18n()
useHead({ title: () => t('admin.nav.agenda') })
const api = useApi()
const f = useFormat()
const toast = useToast()
const errorText = useErrorText()

interface AgendaAdmin {
  admin_view: boolean
  changed_at: string | null
  changed_by: string | null
}
const { data, error, needsTwoFactor } = useAdminData(() => api.get<AgendaAdmin>('/admin/agenda'))
const saving = ref(false)
async function set(v: boolean) {
  saving.value = true
  try {
    data.value = await api.put<AgendaAdmin>('/admin/agenda', { admin_view: v })
    toast.add({ title: v ? t('admin.agenda.turnedOn') : t('admin.agenda.turnedOff'), color: 'success' })
  } catch (e) {
    toast.add({ title: errorText(e), color: 'error' })
  } finally {
    saving.value = false
  }
}
</script>

<template>
  <AdminFrame :error="error" :needs-two-factor="needsTwoFactor">
    <template #toolbar>
      <h1>{{ $t('admin.nav.agenda') }}</h1>
    </template>
    <USkeleton v-if="!data" class="h-40" />
    <section v-else class="max-w-3xl rounded-xl bg-(--ui-bg) p-5 ring-1 ring-(--ui-border)">
      <div class="flex items-start gap-4">
        <span class="grid size-10 shrink-0 place-items-center rounded-xl" :class="data.admin_view ? 'bg-(--ui-primary)/10 text-(--ui-primary)' : 'bg-(--ui-bg-elevated) text-(--ui-text-muted)'">
          <UIcon name="i-lucide-calendar-search" class="size-5" />
        </span>
        <USwitch
          class="min-w-0 flex-1"
          :model-value="data.admin_view"
          :label="$t('admin.agenda.adminView')"
          :description="$t('admin.agenda.adminViewHelp')"
          :disabled="saving"
          data-testid="agenda-admin-view"
          @update:model-value="(v: boolean) => set(v)"
        />
      </div>
      <ul class="mt-4 space-y-1.5 border-t border-(--ui-border) pt-3 text-sm text-(--ui-text-muted)">
        <li class="flex gap-2"><UIcon name="i-lucide-eye" class="mt-0.5 size-4 shrink-0" />{{ $t('admin.agenda.readOnly') }}</li>
        <li class="flex gap-2"><UIcon name="i-lucide-bell-off" class="mt-0.5 size-4 shrink-0" />{{ $t('admin.agenda.unchanged') }}</li>
        <li class="flex gap-2"><UIcon name="i-lucide-shield-check" class="mt-0.5 size-4 shrink-0" />{{ $t('admin.agenda.who') }}</li>
      </ul>
      <p v-if="data.changed_at" class="mt-3 text-xs text-(--ui-text-dimmed)">
        {{ $t('admin.agenda.changed', { when: f.relative(data.changed_at) }) }} · <bdi>{{ data.changed_by }}</bdi>
      </p>
    </section>
  </AdminFrame>
</template>
