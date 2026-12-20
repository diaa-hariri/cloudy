<script setup lang="ts">
import type { AdminUser, AppId } from '~/utils/types'

definePageMeta({ layout: 'app', middleware: 'admin' })
const { t } = useI18n()
useHead({ title: () => t('admin.nav.users') })
const api = useApi()
const f = useFormat()
const errorText = useErrorText()
const toast = useToast()
const { session } = useSession()
const adminApps = useAdminApps()
const appIds = adminApps.ids

const query = ref('')
const filter = ref<'all' | 'enabled' | 'disabled'>('all')
const { data, error, needsTwoFactor, reload } = useAdminData(async () => {
  const params = new URLSearchParams({ limit: '200' })
  if (query.value.trim()) params.set('q', query.value.trim())
  if (filter.value !== 'all') params.set('enabled', String(filter.value === 'enabled'))
  return (await api.get<{ users: AdminUser[] }>('/admin/users?' + params)).users
})
let timer: ReturnType<typeof setTimeout> | undefined
watch(query, () => {
  clearTimeout(timer)
  timer = setTimeout(reload, 250)
})
watch(filter, reload)
const filters = computed(() => [
  { label: t('admin.users.all'), value: 'all' },
  { label: t('admin.users.active'), value: 'enabled' },
  { label: t('admin.users.inactive'), value: 'disabled' },
])

// --- create ---------------------------------------------------------------------------------------
const creating = ref(false)
// New accounts: Drive and Lens on as before; Basket, Agenda and Tempo only when ticked (never granted by default).
const newApps = () => adminApps.map({}, (a) => a === 'drive' || a === 'lens')
const form = reactive({ email: '', full_name: '', apps: newApps(), admin: false })
const createBusy = ref(false)
const createError = ref('')
const activationLink = ref<{ url: string; delivered: boolean } | null>(null)
function openCreate() {
  Object.assign(form, { email: '', full_name: '', apps: newApps(), admin: false })
  createError.value = ''
  activationLink.value = null
  creating.value = true
}
async function create() {
  createBusy.value = true
  createError.value = ''
  try {
    const r = await api.post<{ activation_url: string; delivered: boolean }>('/admin/users', {
      email: form.email.trim(),
      full_name: form.full_name.trim(),
      apps: { ...form.apps },
      admin: form.admin,
    })
    activationLink.value = { url: r.activation_url, delivered: r.delivered }
    reload()
  } catch (e) {
    createError.value = errorText(e, { account_exists: t('admin.users.exists'), validation_error: t('admin.invalid') })
  } finally {
    createBusy.value = false
  }
}

// --- details --------------------------------------------------------------------------------------
const selected = ref<AdminUser | null>(null)
const edit = reactive({ full_name: '', apps: {} as Record<AppId, boolean>, admin: false, enabled: true, quotaGb: 0 })
const saving = ref(false)
const detailLink = ref<string | null>(null)
const GB = 1e9
function openUser(u: AdminUser) {
  selected.value = u
  detailLink.value = null
  Object.assign(edit, {
    full_name: u.full_name,
    apps: adminApps.map(u.apps, () => false),
    admin: u.admin,
    enabled: u.enabled,
    quotaGb: Math.round((u.quota_bytes / GB) * 10) / 10,
  })
}
const isSelf = computed(() => selected.value?.email === session.value?.user.email)
async function save() {
  const u = selected.value!
  const body: Record<string, unknown> = {}
  if (edit.full_name.trim() !== u.full_name) body.full_name = edit.full_name.trim()
  // Only the apps whose switch changed: the others keep their access exactly as it is.
  const changed = appIds.value.filter((a) => edit.apps[a] !== !!u.apps[a])
  if (changed.length) body.apps = Object.fromEntries(changed.map((a) => [a, edit.apps[a]]))
  if (edit.admin !== u.admin) body.admin = edit.admin
  if (edit.enabled !== u.enabled) body.enabled = edit.enabled
  const quota = Math.max(0, Math.round(Number(edit.quotaGb || 0) * GB))
  if (quota !== u.quota_bytes) body.quota_bytes = quota
  if (!Object.keys(body).length) return (selected.value = null)
  saving.value = true
  try {
    const updated = await api.patch<AdminUser>(`/admin/users/${u.id}`, body)
    toast.add({ title: t('common.saved'), color: 'success', icon: 'i-lucide-circle-check' })
    selected.value = null
    data.value = (data.value || []).map((x) => (x.id === updated.id ? updated : x))
  } catch (e) {
    toast.add({ title: errorText(e, { self_lockout: t('admin.users.selfLockout'), protected_account: t('admin.users.protected') }), color: 'error' })
  } finally {
    saving.value = false
  }
}
// Account deletion (cloudy_core.account_deletion): disabled now, deleted after 7 days unless cancelled.
const confirmDeletion = ref(false)
const deleting = ref(false)
async function reloadSelected() {
  await reload()
  const fresh = (data.value || []).find((x) => x.id === selected.value?.id)
  if (fresh) openUser(fresh)
}
async function scheduleDeletion() {
  deleting.value = true
  try {
    await api.post(`/admin/users/${selected.value!.id}/deletion`)
    confirmDeletion.value = false
    toast.add({ title: t('admin.users.deletion.done'), color: 'success', icon: 'i-lucide-circle-check' })
    await reloadSelected()
  } catch (e) {
    toast.add({ title: errorText(e, { last_admin: t('account.deletion.lastAdmin'), self_lockout: t('admin.users.selfLockout') }), color: 'error' })
  } finally {
    deleting.value = false
  }
}
async function cancelDeletion() {
  deleting.value = true
  try {
    await api.del(`/admin/users/${selected.value!.id}/deletion`)
    toast.add({ title: t('admin.users.deletion.cancelled'), color: 'success', icon: 'i-lucide-circle-check' })
    await reloadSelected()
  } catch (e) {
    toast.add({ title: errorText(e), color: 'error' })
  } finally {
    deleting.value = false
  }
}
async function action(kind: 'sessions' | 'twofactor' | 'activation') {
  const u = selected.value!
  try {
    if (kind === 'sessions') {
      await api.post(`/admin/users/${u.id}/sessions/revoke`)
      toast.add({ title: t('admin.users.sessionsRevoked'), color: 'success' })
    } else if (kind === 'twofactor') {
      await api.del(`/admin/users/${u.id}/two-factor`)
      toast.add({ title: t('admin.users.twoFactorReset'), color: 'success' })
      reload()
    } else {
      detailLink.value = (await api.post<{ activation_url: string }>(`/admin/users/${u.id}/activation`)).activation_url
    }
  } catch (e) {
    toast.add({ title: errorText(e, { account_disabled: t('admin.users.disabledFirst') }), color: 'error' })
  }
}
</script>

<template>
  <AdminFrame :error="error" :needs-two-factor="needsTwoFactor">
    <template #toolbar>
      <h1>{{ $t('admin.nav.users') }}</h1>
      <div class="ms-auto flex items-center gap-2">
        <UInput v-model="query" icon="i-lucide-search" :placeholder="$t('admin.users.search')" class="w-40 sm:w-64" :aria-label="$t('admin.users.search')" />
        <UButton icon="i-lucide-user-plus" @click="openCreate"><span class="hidden sm:inline">{{ $t('admin.users.create') }}</span></UButton>
      </div>
    </template>
    <UTabs v-model="filter" :items="filters" :content="false" variant="link" size="sm" class="mb-4" />
    <div v-if="!data" class="space-y-2"><USkeleton v-for="i in 5" :key="i" class="h-14" /></div>
    <p v-else-if="!data.length" class="py-16 text-center text-sm text-(--ui-text-muted)">{{ $t('admin.users.none') }}</p>
    <div v-else class="overflow-x-auto rounded-xl ring-1 ring-(--ui-border)">
      <table class="w-full text-sm">
        <thead class="bg-(--ui-bg-muted) text-start text-xs text-(--ui-text-muted)">
          <tr>
            <th class="px-4 py-2.5 text-start font-medium">{{ $t('admin.users.account') }}</th>
            <th class="px-4 py-2.5 text-start font-medium">{{ $t('admin.users.apps') }}</th>
            <th class="hidden px-4 py-2.5 text-start font-medium md:table-cell">{{ $t('admin.users.storage') }}</th>
            <th class="hidden px-4 py-2.5 text-start font-medium lg:table-cell">{{ $t('admin.users.lastActive') }}</th>
            <th class="px-4 py-2.5 text-start font-medium">{{ $t('admin.users.status') }}</th>
          </tr>
        </thead>
        <tbody class="divide-y divide-(--ui-border)">
          <tr v-for="u in data" :key="u.id" class="cursor-pointer bg-(--ui-bg) hover:bg-(--ui-bg-elevated)/60" tabindex="0" @click="openUser(u)" @keydown.enter="openUser(u)">
            <td class="px-4 py-3">
              <div class="flex items-center gap-3">
                <UAvatar :text="u.full_name.slice(0, 1).toUpperCase()" size="sm" />
                <div class="min-w-0">
                  <p class="truncate font-medium text-(--ui-text-highlighted)">
                    {{ u.full_name }}
                    <UBadge v-if="u.admin" size="sm" variant="subtle" class="ms-1">{{ $t('admin.users.adminBadge') }}</UBadge>
                  </p>
                  <p class="truncate text-xs text-(--ui-text-muted)">{{ u.email }}</p>
                </div>
              </div>
            </td>
            <td class="px-4 py-3">
              <div class="flex gap-1">
                <UBadge v-for="a in appIds.filter((x) => u.apps[x])" :key="a" color="neutral" variant="outline" size="sm">{{ $t(`apps.${a}.name`) }}</UBadge>
                <span v-if="!appIds.some((x) => u.apps[x])" class="text-(--ui-text-dimmed)">—</span>
              </div>
            </td>
            <td class="hidden px-4 py-3 tabular-nums text-(--ui-text-muted) md:table-cell">
              {{ f.bytes(u.used_bytes) }}<span v-if="u.quota_bytes"> / {{ f.bytes(u.quota_bytes) }}</span>
            </td>
            <td class="hidden px-4 py-3 text-(--ui-text-muted) lg:table-cell">{{ f.relative(u.last_active_at) }}</td>
            <td class="px-4 py-3">
              <UBadge v-if="u.deletion_due_at" color="warning" variant="subtle" size="sm">{{ $t('admin.users.deletion.badge', { date: f.date(u.deletion_due_at) }) }}</UBadge>
              <UBadge v-else :color="u.enabled ? 'success' : 'neutral'" variant="subtle" size="sm">{{ u.enabled ? $t('admin.users.active') : $t('admin.users.inactive') }}</UBadge>
              <UIcon v-if="u.two_factor" name="i-lucide-shield-check" class="ms-1.5 size-4 align-middle text-(--ui-success)" :aria-label="$t('account.twoFactor')" />
            </td>
          </tr>
        </tbody>
      </table>
    </div>

    <UModal v-model:open="creating" :title="$t('admin.users.create')" :description="$t('admin.users.createHelp')">
      <template #body>
        <div v-if="activationLink" class="space-y-3">
          <UAlert color="success" variant="subtle" icon="i-lucide-circle-check" :title="$t('admin.users.created')" :description="activationLink.delivered ? $t('admin.linkSent') : $t('admin.linkNotSent')" />
          <CopyField :value="activationLink.url" :label="$t('admin.users.activationLink')" />
        </div>
        <form v-else id="create-user" class="space-y-4" @submit.prevent="create">
          <UAlert v-if="createError" color="error" variant="subtle" :title="createError" />
          <UFormField :label="$t('account.fullName')" required><UInput v-model="form.full_name" class="w-full" maxlength="140" /></UFormField>
          <UFormField :label="$t('common.email')" required><UInput v-model="form.email" type="email" class="w-full" /></UFormField>
          <fieldset class="space-y-2">
            <legend class="mb-1 text-sm font-medium text-(--ui-text)">{{ $t('admin.users.apps') }}</legend>
            <UCheckbox v-for="a in appIds" :key="a" v-model="form.apps[a]" :label="$t(`apps.${a}.name`)" :description="adminApps.isOff(a) ? $t('admin.users.appOff') : undefined" />
          </fieldset>
          <USwitch v-model="form.admin" :label="$t('admin.users.makeAdmin')" :description="$t('admin.users.adminHelp')" />
        </form>
      </template>
      <template #footer>
        <div class="flex w-full justify-end gap-2">
          <UButton color="neutral" variant="ghost" @click="creating = false">{{ activationLink ? $t('common.close') : $t('common.cancel') }}</UButton>
          <UButton v-if="!activationLink" type="submit" form="create-user" :loading="createBusy" :disabled="!form.email.trim() || !form.full_name.trim()">{{ $t('admin.users.create') }}</UButton>
        </div>
      </template>
    </UModal>

    <USlideover :open="!!selected" :title="selected?.full_name" :description="selected?.email" @update:open="(v) => !v && (selected = null)">
      <template #body>
        <div v-if="selected" class="space-y-6">
          <UAlert v-if="selected.protected" color="neutral" variant="subtle" icon="i-lucide-lock" :title="$t('admin.users.protected')" />
          <dl class="grid grid-cols-2 gap-3 text-sm">
            <div><dt class="text-(--ui-text-muted)">{{ $t('admin.users.createdAt') }}</dt><dd>{{ f.date(selected.created_at, false) }}</dd></div>
            <div><dt class="text-(--ui-text-muted)">{{ $t('admin.users.lastActive') }}</dt><dd>{{ f.relative(selected.last_active_at) }}</dd></div>
            <div><dt class="text-(--ui-text-muted)">{{ $t('account.twoFactor') }}</dt><dd>{{ selected.two_factor ? $t('admin.yes') : $t('admin.no') }}</dd></div>
            <div><dt class="text-(--ui-text-muted)">{{ $t('admin.users.emailVerified') }}</dt><dd>{{ selected.email_verified ? $t('admin.yes') : $t('admin.no') }}</dd></div>
          </dl>
          <fieldset :disabled="selected.protected" class="space-y-4">
            <UFormField :label="$t('account.fullName')"><UInput v-model="edit.full_name" class="w-full" maxlength="140" /></UFormField>
            <div class="space-y-2">
              <p class="text-sm font-medium">{{ $t('admin.users.apps') }}</p>
              <USwitch v-for="a in appIds" :key="a" v-model="edit.apps[a]" :label="$t(`apps.${a}.name`)" :description="adminApps.isOff(a) ? $t('admin.users.appOff') : undefined" />
            </div>
            <USwitch v-model="edit.admin" :label="$t('admin.users.makeAdmin')" :disabled="isSelf" />
            <USwitch v-model="edit.enabled" :label="$t('admin.users.enabled')" :description="$t('admin.users.enabledHelp')" :disabled="isSelf" />
            <UFormField :label="$t('admin.users.quota')" :help="$t('admin.users.quotaHelp', { used: f.bytes(selected.used_bytes) })">
              <UInput v-model.number="edit.quotaGb" type="number" min="0" step="0.5" class="w-40"><template #trailing><span class="text-xs text-(--ui-text-muted)">GB</span></template></UInput>
            </UFormField>
          </fieldset>
          <AdminUserDevices :account-id="selected.id" :locked="selected.protected" />
          <div v-if="!selected.protected" class="space-y-2 border-t border-(--ui-border) pt-5">
            <p class="text-sm font-medium">{{ $t('admin.users.actions') }}</p>
            <UButton block color="neutral" variant="outline" icon="i-lucide-log-out" @click="action('sessions')">{{ $t('admin.users.revokeSessions') }}</UButton>
            <UButton v-if="selected.two_factor" block color="neutral" variant="outline" icon="i-lucide-shield-off" @click="action('twofactor')">{{ $t('admin.users.resetTwoFactor') }}</UButton>
            <UButton block color="neutral" variant="outline" icon="i-lucide-key-round" @click="action('activation')">{{ $t('admin.users.newActivation') }}</UButton>
            <CopyField v-if="detailLink" :value="detailLink" :label="$t('admin.users.activationLink')" />
          </div>
          <div v-if="!selected.protected && !isSelf" class="space-y-2 border-t border-(--ui-border) pt-5">
            <p class="text-sm font-medium">{{ $t('admin.users.deletion.title') }}</p>
            <template v-if="selected.deletion_due_at">
              <UAlert color="warning" variant="subtle" icon="i-lucide-clock" :title="$t('admin.users.deletion.scheduled', { date: f.date(selected.deletion_due_at) })" :description="$t('admin.users.deletion.scheduledHelp')" />
              <UButton block color="neutral" variant="outline" icon="i-lucide-undo-2" :loading="deleting" @click="cancelDeletion">{{ $t('admin.users.deletion.cancel') }}</UButton>
            </template>
            <template v-else>
              <p class="text-xs text-(--ui-text-muted)">{{ $t('admin.users.deletion.help') }}</p>
              <UButton block color="error" variant="soft" icon="i-lucide-user-x" @click="confirmDeletion = true">{{ $t('admin.users.deletion.button') }}</UButton>
            </template>
          </div>
        </div>
      </template>
      <template #footer>
        <div class="flex w-full justify-end gap-2">
          <UButton color="neutral" variant="ghost" @click="selected = null">{{ $t('common.cancel') }}</UButton>
          <UButton v-if="!selected?.protected" :loading="saving" @click="save">{{ $t('common.save') }}</UButton>
        </div>
      </template>
    </USlideover>
    <UModal v-model:open="confirmDeletion" :title="$t('admin.users.deletion.confirmTitle', { name: selected?.full_name ?? '' })" :description="$t('admin.users.deletion.confirmText')">
      <template #footer>
        <div class="flex w-full justify-end gap-2">
          <UButton color="neutral" variant="ghost" @click="confirmDeletion = false">{{ $t('common.cancel') }}</UButton>
          <UButton color="error" :loading="deleting" @click="scheduleDeletion">{{ $t('admin.users.deletion.button') }}</UButton>
        </div>
      </template>
    </UModal>
  </AdminFrame>
</template>
