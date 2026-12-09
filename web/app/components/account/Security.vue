<script setup lang="ts">
import type { Account } from '~/utils/types'

const props = defineProps<{ account: Account }>()
const emit = defineEmits<{ changed: [] }>()
const { t } = useI18n()
const api = useApi()
const toast = useToast()
const errorText = useErrorText()
const { load } = useSession()

// Password change
const current = ref('')
const next = ref('')
const pwBusy = ref(false)
const pwError = ref('')

async function changePassword() {
  pwBusy.value = true
  pwError.value = ''
  try {
    await api.post('/account/password', { current_password: current.value, new_password: next.value })
    current.value = next.value = ''
    await load()
    toast.add({ title: t('account.passwordChanged'), color: 'success', icon: 'i-lucide-circle-check' })
  } catch (e) {
    pwError.value = errorText(e, { wrong_password: t('account.wrongPassword') })
  } finally {
    pwBusy.value = false
  }
}

// Two-factor enrollment: password → secret and QR → first code.
const step = ref<'idle' | 'password' | 'scan' | 'disable'>('idle')
const tfPassword = ref('')
const setup = ref<{ secret: string; otpauth_uri: string } | null>(null)
const tfCode = ref<number[]>([])
const tfBusy = ref(false)
const tfError = ref('')

function reset() {
  step.value = 'idle'
  tfPassword.value = ''
  setup.value = null
  tfCode.value = []
  tfError.value = ''
}

async function start() {
  tfBusy.value = true
  tfError.value = ''
  try {
    setup.value = await api.post<{ secret: string; otpauth_uri: string }>('/account/two-factor/setup', { password: tfPassword.value })
    tfPassword.value = ''
    step.value = 'scan'
  } catch (e) {
    tfError.value = errorText(e, { wrong_password: t('account.wrongPassword') })
  } finally {
    tfBusy.value = false
  }
}

async function confirm() {
  if (tfCode.value.join('').length !== 6 || tfBusy.value) return
  tfBusy.value = true
  tfError.value = ''
  try {
    await api.post('/account/two-factor/confirm', { code: tfCode.value.join('') })
    reset()
    await load()
    emit('changed')
    toast.add({ title: t('account.enabled'), color: 'success', icon: 'i-lucide-shield-check' })
  } catch (e) {
    tfError.value = errorText(e, { invalid_code: t('account.invalidCode') })
    tfCode.value = []
  } finally {
    tfBusy.value = false
  }
}

async function disable() {
  tfBusy.value = true
  tfError.value = ''
  try {
    await api.post('/account/two-factor/disable', { password: tfPassword.value, code: tfCode.value.join('') })
    reset()
    await load()
    emit('changed')
    toast.add({ title: t('account.disabledDone'), color: 'success', icon: 'i-lucide-circle-check' })
  } catch (e) {
    tfError.value = errorText(e, { wrong_password: t('account.wrongPassword'), invalid_code: t('account.invalidCode') })
  } finally {
    tfBusy.value = false
  }
}

const groupedSecret = computed(() => setup.value?.secret.match(/.{1,4}/g)?.join(' ') ?? '')
</script>

<template>
  <div class="space-y-6">
    <AccountSection :title="$t('account.changePassword')">
      <form class="max-w-md space-y-4" @submit.prevent="changePassword">
        <input type="email" :value="account.email" autocomplete="username" class="hidden" aria-hidden="true" tabindex="-1" readonly>
        <UAlert v-if="pwError" color="error" variant="subtle" icon="i-lucide-circle-alert" :title="pwError" role="alert" />
        <UFormField :label="$t('account.currentPassword')" name="current_password" required>
          <PasswordInput v-model="current" autocomplete="current-password" />
        </UFormField>
        <UFormField :label="$t('account.newPassword')" :help="$t('password.hint')" name="new_password" required>
          <PasswordInput v-model="next" autocomplete="new-password" />
        </UFormField>
        <UButton type="submit" :loading="pwBusy" :disabled="!current || !next">{{ $t('account.changePassword') }}</UButton>
      </form>
    </AccountSection>

    <AccountSection :title="$t('account.twoFactor')">
      <div class="flex flex-wrap items-start justify-between gap-4">
        <div class="flex items-start gap-3">
          <UIcon
            :name="props.account.two_factor ? 'i-lucide-shield-check' : 'i-lucide-shield-alert'"
            class="mt-0.5 size-5 shrink-0"
            :class="props.account.two_factor ? 'text-(--ui-success)' : 'text-(--ui-warning)'"
          />
          <div>
            <p class="text-sm text-(--ui-text)">{{ props.account.two_factor ? $t('account.twoFactorOn') : $t('account.twoFactorOff') }}</p>
            <p v-if="props.account.admin" class="mt-1 text-sm text-(--ui-text-muted)">{{ $t('account.twoFactorRequired') }}</p>
          </div>
        </div>
        <template v-if="step === 'idle'">
          <UButton v-if="!props.account.two_factor" @click="step = 'password'">{{ $t('account.enable') }}</UButton>
          <UButton v-else color="neutral" variant="outline" @click="step = 'disable'">{{ $t('account.disable') }}</UButton>
        </template>
      </div>

      <UAlert v-if="tfError" class="mt-5" color="error" variant="subtle" icon="i-lucide-circle-alert" :title="tfError" role="alert" />

      <form v-if="step === 'password'" class="mt-5 max-w-md space-y-4" @submit.prevent="start">
        <p class="text-sm text-(--ui-text-muted)">{{ $t('account.setupStep1') }}</p>
        <input type="email" :value="account.email" autocomplete="username" class="hidden" aria-hidden="true" tabindex="-1" readonly>
        <UFormField :label="$t('common.password')" name="password" required>
          <PasswordInput v-model="tfPassword" autocomplete="current-password" />
        </UFormField>
        <div class="flex gap-2">
          <UButton type="submit" :loading="tfBusy" :disabled="!tfPassword">{{ $t('common.continue') }}</UButton>
          <UButton color="neutral" variant="ghost" @click="reset">{{ $t('common.cancel') }}</UButton>
        </div>
      </form>

      <form v-else-if="step === 'scan' && setup" class="mt-5 space-y-5" @submit.prevent="confirm">
        <p class="text-sm text-(--ui-text-muted)">{{ $t('account.setupStep2') }}</p>
        <div class="flex flex-wrap items-center gap-6">
          <QrCode :value="setup.otpauth_uri" :label="$t('account.twoFactor')" />
          <div>
            <p class="text-xs font-medium uppercase tracking-wide text-(--ui-text-muted)">{{ $t('account.manualKey') }}</p>
            <code dir="ltr" class="mt-1 block font-mono text-sm text-(--ui-text-highlighted) select-all">{{ groupedSecret }}</code>
          </div>
        </div>
        <UFormField :label="$t('account.setupStep3')" name="code">
          <div dir="ltr">
            <UPinInput v-model="tfCode" :length="6" type="number" otp size="lg" @complete="confirm" />
          </div>
        </UFormField>
        <div class="flex gap-2">
          <UButton type="submit" :loading="tfBusy" :disabled="tfCode.join('').length !== 6">{{ $t('account.enable') }}</UButton>
          <UButton color="neutral" variant="ghost" @click="reset">{{ $t('common.cancel') }}</UButton>
        </div>
      </form>

      <form v-else-if="step === 'disable'" class="mt-5 max-w-md space-y-4" @submit.prevent="disable">
        <p class="text-sm text-(--ui-text-muted)">{{ $t('account.disableHelp') }}</p>
        <input type="email" :value="account.email" autocomplete="username" class="hidden" aria-hidden="true" tabindex="-1" readonly>
        <UFormField :label="$t('common.password')" name="password" required>
          <PasswordInput v-model="tfPassword" autocomplete="current-password" />
        </UFormField>
        <UFormField :label="$t('signin.codeLabel')" name="code" required>
          <div dir="ltr">
            <UPinInput v-model="tfCode" :length="6" type="number" otp size="lg" />
          </div>
        </UFormField>
        <div class="flex gap-2">
          <UButton type="submit" color="error" :loading="tfBusy" :disabled="!tfPassword || tfCode.join('').length !== 6">{{ $t('account.disable') }}</UButton>
          <UButton color="neutral" variant="ghost" @click="reset">{{ $t('common.cancel') }}</UButton>
        </div>
      </form>
    </AccountSection>
  </div>
</template>
