<script setup lang="ts">
import type { Invitation } from '~/utils/types'

definePageMeta({ layout: 'app', middleware: 'admin' })
const { t } = useI18n()
useHead({ title: () => t('admin.nav.invitations') })
const api = useApi()
const f = useFormat()
const errorText = useErrorText()
const toast = useToast()
const adminApps = useAdminApps()
const appIds = adminApps.ids
// Drive and Lens on as before; Basket, Agenda and Tempo only when ticked (never granted by default).
const newApps = () => adminApps.map({}, (a) => a === 'drive' || a === 'lens')

const status = ref<'pending' | 'accepted' | 'expired' | 'revoked'>('pending')
const tabs = computed(() => (['pending', 'accepted', 'expired', 'revoked'] as const).map((s) => ({ label: t(`admin.invitations.status.${s}`), value: s })))
const { data, error, needsTwoFactor, reload } = useAdminData(
  async () => (await api.get<{ invitations: Invitation[] }>(`/admin/invitations?status=${status.value}&limit=200`)).invitations,
)
watch(status, reload)

const open = ref(false)
const form = reactive({ email: '', apps: newApps(), admin: false })
const busy = ref(false)
const formError = ref('')
const result = ref<{ url: string; delivered: boolean } | null>(null)
function start() {
  Object.assign(form, { email: '', apps: newApps(), admin: false })
  formError.value = ''
  result.value = null
  open.value = true
}
async function invite() {
  busy.value = true
  formError.value = ''
  try {
    const r = await api.post<{ accept_url: string; delivered: boolean }>('/admin/invitations', {
      email: form.email.trim(),
      apps: { ...form.apps },
      admin: form.admin,
    })
    result.value = { url: r.accept_url, delivered: r.delivered }
    if (status.value === 'pending') reload()
  } catch (e) {
    formError.value = errorText(e, {
      account_exists: t('admin.users.exists'),
      invitations_disabled: t('admin.invitations.disabled'),
      validation_error: t('admin.invalid'),
    })
  } finally {
    busy.value = false
  }
}
async function revoke(inv: Invitation) {
  try {
    await api.del(`/admin/invitations/${inv.id}`)
    toast.add({ title: t('admin.invitations.revoked'), color: 'success' })
    reload()
  } catch (e) {
    toast.add({ title: errorText(e), color: 'error' })
  }
}
</script>

<template>
  <AdminFrame :error="error" :needs-two-factor="needsTwoFactor">
    <template #toolbar>
      <h1>{{ $t('admin.nav.invitations') }}</h1>
      <UButton class="ms-auto" icon="i-lucide-mail-plus" @click="start">{{ $t('admin.invitations.create') }}</UButton>
    </template>
    <UTabs v-model="status" :items="tabs" :content="false" variant="link" size="sm" class="mb-4" />
    <div v-if="!data" class="space-y-2"><USkeleton v-for="i in 3" :key="i" class="h-14" /></div>
    <div v-else-if="!data.length" class="py-16 text-center">
      <UIcon name="i-lucide-mail" class="size-8 text-(--ui-text-dimmed)" />
      <p class="mt-2 text-sm text-(--ui-text-muted)">{{ $t('admin.invitations.none') }}</p>
    </div>
    <ul v-else class="divide-y divide-(--ui-border) rounded-xl bg-(--ui-bg) ring-1 ring-(--ui-border)">
      <li v-for="inv in data" :key="inv.id" class="flex flex-wrap items-center gap-3 px-4 py-3 text-sm">
        <div class="min-w-0 flex-1">
          <p class="truncate font-medium text-(--ui-text-highlighted)">
            {{ inv.email }}<UBadge v-if="inv.admin" size="sm" variant="subtle" class="ms-2">{{ $t('admin.users.adminBadge') }}</UBadge>
          </p>
          <p class="text-xs text-(--ui-text-muted)">
            {{ $t('admin.invitations.by', { who: inv.invited_by, when: f.relative(inv.created_at) }) }} ·
            <template v-if="inv.status === 'pending'">{{ $t('admin.invitations.expires', { when: f.relative(inv.expires_at) }) }}</template>
            <template v-else-if="inv.status === 'accepted'">{{ $t('admin.invitations.acceptedAt', { when: f.relative(inv.accepted_at) }) }}</template>
            <template v-else-if="inv.status === 'revoked'">{{ $t('admin.invitations.revokedAt', { when: f.relative(inv.revoked_at) }) }}</template>
            <template v-else>{{ $t('admin.invitations.expiredAt', { when: f.relative(inv.expires_at) }) }}</template>
          </p>
        </div>
        <div class="flex gap-1">
          <UBadge v-for="a in appIds.filter((x) => inv.apps[x])" :key="a" color="neutral" variant="outline" size="sm">{{ $t(`apps.${a}.name`) }}</UBadge>
        </div>
        <UButton v-if="inv.status === 'pending'" color="error" variant="ghost" size="sm" icon="i-lucide-x" @click="revoke(inv)">{{ $t('admin.invitations.revoke') }}</UButton>
      </li>
    </ul>

    <UModal v-model:open="open" :title="$t('admin.invitations.create')" :description="$t('admin.invitations.createHelp')">
      <template #body>
        <div v-if="result" class="space-y-3">
          <UAlert color="success" variant="subtle" icon="i-lucide-circle-check" :title="$t('admin.invitations.created')" :description="result.delivered ? $t('admin.linkSent') : $t('admin.linkNotSent')" />
          <CopyField :value="result.url" :label="$t('admin.invitations.link')" />
        </div>
        <form v-else id="invite" class="space-y-4" @submit.prevent="invite">
          <UAlert v-if="formError" color="error" variant="subtle" :title="formError" />
          <UFormField :label="$t('common.email')" required><UInput v-model="form.email" type="email" class="w-full" /></UFormField>
          <fieldset class="space-y-2">
            <legend class="mb-1 text-sm font-medium">{{ $t('admin.users.apps') }}</legend>
            <UCheckbox v-for="a in appIds" :key="a" v-model="form.apps[a]" :label="$t(`apps.${a}.name`)" :description="adminApps.isOff(a) ? $t('admin.users.appOff') : undefined" />
          </fieldset>
          <USwitch v-model="form.admin" :label="$t('admin.users.makeAdmin')" :description="$t('admin.users.adminHelp')" />
        </form>
      </template>
      <template #footer>
        <div class="flex w-full justify-end gap-2">
          <UButton color="neutral" variant="ghost" @click="open = false">{{ result ? $t('common.close') : $t('common.cancel') }}</UButton>
          <UButton v-if="!result" type="submit" form="invite" :loading="busy" :disabled="!form.email.trim()">{{ $t('admin.invitations.send') }}</UButton>
        </div>
      </template>
    </UModal>
  </AdminFrame>
</template>
