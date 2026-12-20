<script setup lang="ts">
import { isProblem } from '~/utils/problem'
import type { PlatformSettings } from '~/utils/types'

definePageMeta({ layout: 'app', middleware: 'admin' })
const { t } = useI18n()
useHead({ title: () => t('admin.nav.settings') })
const api = useApi()
const errorText = useErrorText()
const toast = useToast()

const { data, error, needsTwoFactor } = useAdminData(() => api.get<PlatformSettings>('/admin/settings'))
const draft = ref<PlatformSettings | null>(null)
watch(data, (v) => (draft.value = v ? structuredClone(toRaw(v)) : null), { immediate: true })

type NumKey = { [K in keyof PlatformSettings]: PlatformSettings[K] extends number ? K : never }[keyof PlatformSettings]
const security: { key: NumKey; unit: string }[] = [
  { key: 'session_idle_hours', unit: 'h' },
  { key: 'session_max_age_days', unit: 'd' },
  { key: 'login_max_failures', unit: '' },
  { key: 'login_lockout_minutes', unit: 'min' },
  { key: 'min_password_length', unit: '' },
  { key: 'min_password_score', unit: '0–4' },
  { key: 'invitation_ttl_hours', unit: 'h' },
  { key: 'verification_ttl_hours', unit: 'h' },
  { key: 'recovery_ttl_minutes', unit: 'min' },
  { key: 'audit_retention_days', unit: 'd' },
]
const storageKeys: { key: string; unit: string }[] = [
  { key: 'default_quota_gb', unit: 'GB' },
  { key: 'max_upload_size_gb', unit: 'GB' },
  { key: 'max_parallel_uploads', unit: '' },
  { key: 'upload_ticket_minutes', unit: 'min' },
  { key: 'upload_idle_hours', unit: 'h' },
  { key: 'download_ttl_minutes', unit: 'min' },
  { key: 'media_download_hours', unit: 'h' },
  { key: 'gc_grace_hours', unit: 'h' },
  { key: 'quarantine_retention_days', unit: 'd' },
]
// Administrators' 2FA policy: its own request, confirmed with the password and, if this administrator uses 2FA,
// the authenticator code (PUT /admin/settings/admin-two-factor). Not part of Save.
const { session } = useSession()
const policy = ref<{ required: boolean } | null>(null)
const policyPassword = ref('')
const policyCode = ref<(number | undefined)[]>([])
const policyBusy = ref(false)
const policyError = ref('')
const ownTwoFactor = computed(() => !!session.value?.two_factor)
const policyBlocked = computed(() => !!policy.value?.required && !ownTwoFactor.value)
const policyReady = computed(() => !!policyPassword.value && (!ownTwoFactor.value || policyCode.value.join('').length === 6))
function askPolicy(required: boolean) {
  policy.value = { required }
  policyPassword.value = ''
  policyCode.value = []
  policyError.value = ''
}
async function applyPolicy() {
  if (!policy.value || !data.value || !draft.value) return
  policyBusy.value = true
  policyError.value = ''
  try {
    const body: Record<string, unknown> = { required: policy.value.required, password: policyPassword.value }
    if (ownTwoFactor.value) body.code = policyCode.value.join('')
    const saved = await api.put<PlatformSettings>('/admin/settings/admin-two-factor', body)
    // Only this field: other unsaved edits in the form stay as they are.
    data.value.admin_two_factor_required = saved.admin_two_factor_required
    draft.value.admin_two_factor_required = saved.admin_two_factor_required
    toast.add({ title: t(saved.admin_two_factor_required ? 'admin.settings.adminTwoFactorDialog.onDone' : 'admin.settings.adminTwoFactorDialog.offDone'), color: 'success', icon: 'i-lucide-circle-check' })
    policy.value = null
  } catch (e) {
    policyError.value = errorText(e, {
      wrong_password: t('account.wrongPassword'),
      invalid_code: t('account.invalidCode'),
      two_factor_not_enabled: t('admin.settings.adminTwoFactorDialog.needOwn'),
    })
  } finally {
    policyBusy.value = false
  }
}
const policies = computed(() => (['invitation', 'admin', 'open'] as const).map((p) => ({ label: t(`admin.settings.policies.${p}`), value: p })))

// Only changed values are sent, so a stale tab cannot overwrite another administrator's change.
const changes = computed(() => {
  const a = data.value
  const b = draft.value
  if (!a || !b) return {}
  const out: Record<string, unknown> = {}
  for (const k of ['server_name', 'registration_policy', 'share_links_enabled', 'share_link_max_days', ...security.map((s) => s.key)] as const) {
    if (a[k] !== b[k]) out[k] = b[k]
  }
  if (a.default_app_access.drive !== b.default_app_access.drive || a.default_app_access.lens !== b.default_app_access.lens) {
    out.default_app_access = { ...b.default_app_access }
  }
  const storage: Record<string, unknown> = {}
  for (const { key } of storageKeys) if (a.storage[key] !== b.storage[key]) storage[key] = Number(b.storage[key])
  if (Object.keys(storage).length) out.storage = storage
  return out
})
const dirty = computed(() => Object.keys(changes.value).length > 0)
const saving = ref(false)
const fieldErrors = ref<Record<string, string>>({})
async function save() {
  saving.value = true
  fieldErrors.value = {}
  try {
    data.value = await api.patch<PlatformSettings>('/admin/settings', changes.value)
    toast.add({ title: t('common.saved'), color: 'success', icon: 'i-lucide-circle-check' })
  } catch (e) {
    if (isProblem(e) && Array.isArray(e.extra.errors)) {
      for (const err of e.extra.errors as { field: string; message: string }[]) fieldErrors.value[err.field.split('.').pop()!] = err.message
    }
    const detail = isProblem(e) && typeof e.extra.detail === 'string' ? e.extra.detail : ''
    toast.add({ title: detail || errorText(e, { validation_error: t('admin.invalid') }), color: 'error' })
  } finally {
    saving.value = false
  }
}
function discard() {
  draft.value = data.value ? structuredClone(toRaw(data.value)) : null
  fieldErrors.value = {}
}
</script>

<template>
  <AdminFrame :error="error" :needs-two-factor="needsTwoFactor">
    <template #toolbar>
      <h1>{{ $t('admin.nav.settings') }}</h1>
      <div class="ms-auto flex gap-2">
        <UButton v-if="dirty" color="neutral" variant="ghost" @click="discard">{{ $t('admin.discard') }}</UButton>
        <UButton :disabled="!dirty" :loading="saving" icon="i-lucide-check" @click="save">{{ $t('common.save') }}</UButton>
      </div>
    </template>
    <div v-if="!draft" class="space-y-4"><USkeleton v-for="i in 3" :key="i" class="h-48" /></div>
    <div v-else class="max-w-3xl space-y-6">
      <AccountSection :title="$t('admin.settings.general')">
        <div class="space-y-5">
          <UFormField :label="$t('admin.settings.serverName')" :help="$t('admin.settings.serverNameHelp')" :error="fieldErrors.server_name">
            <UInput v-model="draft.server_name" maxlength="80" class="w-full max-w-sm" />
          </UFormField>
          <UFormField :label="$t('admin.settings.registration')" :help="$t(`admin.settings.policyHelp.${draft.registration_policy}`)">
            <USelect v-model="draft.registration_policy" :items="policies" class="w-full max-w-sm" />
          </UFormField>
          <div class="space-y-2">
            <p class="text-sm font-medium">{{ $t('admin.settings.defaultApps') }}</p>
            <p class="text-xs text-(--ui-text-muted)">{{ $t('admin.settings.defaultAppsHelp') }}</p>
            <USwitch v-model="draft.default_app_access.drive" :label="$t('apps.drive.name')" />
            <USwitch v-model="draft.default_app_access.lens" :label="$t('apps.lens.name')" />
          </div>
        </div>
      </AccountSection>
      <AccountSection :title="$t('shareLinks.title')" :description="$t('admin.settings.linksHelp')">
        <USwitch v-model="draft.share_links_enabled" :label="$t('admin.settings.linksEnabled')" class="mb-4" />
        <UFormField :label="$t('admin.settings.linksMaxDays')" :help="$t('admin.settings.linksMaxDaysHelp')">
          <UInput v-model.number="draft.share_link_max_days" type="number" min="0" max="3650" class="w-40" :disabled="!draft.share_links_enabled">
            <template #trailing><span class="text-xs text-(--ui-text-muted)">d</span></template>
          </UInput>
        </UFormField>
      </AccountSection>
      <AccountSection :title="$t('admin.settings.security')" :description="$t('admin.settings.securityHelp')">
        <USwitch
          :model-value="draft.admin_two_factor_required"
          :label="$t('admin.settings.adminTwoFactor')"
          :description="$t('admin.settings.adminTwoFactorHelp')"
          class="mb-5"
          data-testid="admin-two-factor"
          @update:model-value="(v: boolean) => askPolicy(v)"
        />
        <div class="grid gap-4 sm:grid-cols-2">
          <UFormField v-for="s in security" :key="s.key" :label="$t(`admin.settings.fields.${s.key}`)" :error="fieldErrors[s.key]">
            <UInput v-model.number="draft[s.key]" type="number" min="0" class="w-full">
              <template v-if="s.unit" #trailing><span class="text-xs text-(--ui-text-muted)">{{ s.unit }}</span></template>
            </UInput>
          </UFormField>
        </div>
      </AccountSection>
      <AccountSection :title="$t('admin.settings.storage')" :description="$t('admin.settings.storageHelp')">
        <p class="mb-4 text-sm">
          <span class="text-(--ui-text-muted)">{{ $t('admin.storage.root') }}:</span>
          <code class="ms-1 font-mono text-xs">{{ draft.storage.root || '—' }}</code>
        </p>
        <div class="grid gap-4 sm:grid-cols-2">
          <UFormField v-for="s in storageKeys" :key="s.key" :label="$t(`admin.settings.fields.${s.key}`)" :error="fieldErrors[s.key]">
            <UInput v-model.number="draft.storage[s.key]" type="number" min="0" class="w-full">
              <template v-if="s.unit" #trailing><span class="text-xs text-(--ui-text-muted)">{{ s.unit }}</span></template>
            </UInput>
          </UFormField>
        </div>
      </AccountSection>
    </div>
    <UModal
      :open="!!policy"
      :title="$t(policy?.required ? 'admin.settings.adminTwoFactorDialog.onTitle' : 'admin.settings.adminTwoFactorDialog.offTitle')"
      :description="$t(policy?.required ? 'admin.settings.adminTwoFactorDialog.onBody' : 'admin.settings.adminTwoFactorDialog.offBody')"
      @update:open="(v: boolean) => !v && (policy = null)"
    >
      <template #body>
        <div v-if="policyBlocked" class="space-y-3" data-testid="policy-blocked">
          <p class="text-sm">{{ $t('admin.settings.adminTwoFactorDialog.needOwn') }}</p>
          <UButton to="/account?tab=security" variant="outline" color="neutral" icon="i-lucide-shield-check">{{ $t('admin.settings.adminTwoFactorDialog.openSecurity') }}</UButton>
        </div>
        <form v-else id="policy-form" class="space-y-4" @submit.prevent="applyPolicy">
          <p class="text-sm text-(--ui-text-muted)">{{ $t('admin.settings.adminTwoFactorDialog.confirmHelp') }}</p>
          <UFormField :label="$t('common.password')" name="password" required>
            <PasswordInput v-model="policyPassword" autocomplete="current-password" data-testid="policy-password" />
          </UFormField>
          <UFormField v-if="ownTwoFactor" :label="$t('signin.codeLabel')" name="code" required>
            <div dir="ltr">
              <UPinInput v-model="policyCode" :length="6" type="number" otp size="lg" data-testid="policy-code" />
            </div>
          </UFormField>
          <UAlert v-if="policyError" color="error" variant="subtle" icon="i-lucide-circle-alert" :title="policyError" role="alert" />
        </form>
      </template>
      <template #footer>
        <div class="flex w-full justify-end gap-2">
          <UButton color="neutral" variant="ghost" @click="policy = null">{{ $t('common.cancel') }}</UButton>
          <UButton
            v-if="!policyBlocked"
            type="submit"
            form="policy-form"
            :color="policy?.required ? 'primary' : 'error'"
            :loading="policyBusy"
            :disabled="!policyReady"
            data-testid="policy-confirm"
          >
            {{ $t(policy?.required ? 'admin.settings.adminTwoFactorDialog.turnOn' : 'admin.settings.adminTwoFactorDialog.turnOff') }}
          </UButton>
        </div>
      </template>
    </UModal>
  </AdminFrame>
</template>
