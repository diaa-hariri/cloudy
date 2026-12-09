<script setup lang="ts">
import { isProblem } from '~/utils/problem'
import { safeNext } from '~/utils/navigation'
import type { Account } from '~/utils/types'

definePageMeta({ layout: 'auth', guest: true, guestOnly: true })
const { t } = useI18n()
useHead({ title: () => t('signin.title') })

const route = useRoute()
const { signIn, verify, session } = useSession()
const api = useApi()
const errorText = useErrorText()

const email = ref(typeof route.query.email === 'string' ? route.query.email.slice(0, 140) : '')
const password = ref('')
const challenge = ref<string | null>(null)
const code = ref<number[]>([])
const busy = ref(false)
const error = ref('')
const signedOut = computed(() => route.query.signed_out === '1')
const accountDeleted = computed(() => route.query.account_deleted === '1')
const registrationOpen = ref(false)
onMounted(async () => {
  try {
    registrationOpen.value = (await api.get<{ registration: { open: boolean } }>('/discovery')).registration.open
  } catch {
    // Without discovery the sign-in form still works; the register link stays hidden.
  }
})

async function finish() {
  let start = '/'
  try {
    const account = await api.get<Account>('/account')
    start = startPath(account.preferences.start_app, session.value!)
  } catch {
    // Fall back to the launcher.
  }
  await navigateTo(safeNext(route.query.next) || start, { replace: true })
}

async function submitPassword() {
  busy.value = true
  error.value = ''
  try {
    const answer = await signIn(email.value.trim(), password.value)
    password.value = ''
    if (answer.status === 'two_factor_required') {
      challenge.value = answer.challenge
      code.value = []
    } else {
      await finish()
    }
  } catch (e) {
    error.value = errorText(e, {
      invalid_credentials: t('signin.invalid'),
      too_many_attempts: t('signin.locked'),
      two_factor_setup_required: t('signin.setupRequired'),
      validation_error: t('signin.invalid'),
    })
  } finally {
    busy.value = false
  }
}

async function submitCode() {
  if (code.value.join('').length !== 6 || busy.value) return
  busy.value = true
  error.value = ''
  try {
    await verify(challenge.value!, code.value.join(''))
    await finish()
  } catch (e) {
    if (isProblem(e, 'challenge_expired', 'too_many_attempts', 'invalid_credentials')) {
      challenge.value = null
      error.value = t('signin.codeExpired')
    } else {
      error.value = errorText(e, { invalid_code: t('signin.codeInvalid') })
      code.value = []
    }
  } finally {
    busy.value = false
  }
}

function restart() {
  challenge.value = null
  error.value = ''
}
</script>

<template>
  <div>
    <template v-if="!challenge">
      <h1 class="text-2xl font-semibold text-(--ui-text-highlighted)">{{ $t('signin.title') }}</h1>
      <p class="mt-1.5 text-sm text-(--ui-text-muted)">{{ $t('signin.subtitle') }}</p>
      <UAlert v-if="signedOut && !error" class="mt-5" color="success" variant="subtle" icon="i-lucide-circle-check" :title="$t('signin.signedOut')" />
      <UAlert v-if="accountDeleted && !error" class="mt-5" color="neutral" variant="subtle" icon="i-lucide-user-x" :title="$t('signin.accountDeleted')" />
      <UAlert v-if="error" class="mt-5" color="error" variant="subtle" icon="i-lucide-circle-alert" :title="error" role="alert" />
      <form class="mt-6 space-y-4" novalidate @submit.prevent="submitPassword">
        <UFormField :label="$t('common.email')" name="email" required>
          <UInput v-model="email" type="email" autocomplete="username" inputmode="email" required autofocus class="w-full" size="lg" />
        </UFormField>
        <UFormField :label="$t('common.password')" name="password" required>
          <PasswordInput v-model="password" autocomplete="current-password" />
        </UFormField>
        <UButton type="submit" block size="lg" :loading="busy" :disabled="!email || !password">{{ $t('signin.submit') }}</UButton>
      </form>
      <div class="mt-5 text-center">
        <ULink to="/recover" class="text-sm font-medium text-(--ui-primary) hover:underline">{{ $t('signin.forgot') }}</ULink>
        <ULink v-if="registrationOpen" to="/register" class="ms-4 text-sm font-medium text-(--ui-primary) hover:underline">{{ $t('register.link') }}</ULink>
      </div>
    </template>

    <template v-else>
      <div class="flex size-11 items-center justify-center rounded-full bg-(--ui-color-primary-50) dark:bg-(--ui-color-primary-950)">
        <UIcon name="i-lucide-shield-check" class="size-6 text-(--ui-primary)" />
      </div>
      <h1 class="mt-4 text-2xl font-semibold text-(--ui-text-highlighted)">{{ $t('signin.codeTitle') }}</h1>
      <p class="mt-1.5 text-sm text-(--ui-text-muted)">{{ $t('signin.codeHelp') }}</p>
      <UAlert v-if="error" class="mt-5" color="error" variant="subtle" icon="i-lucide-circle-alert" :title="error" role="alert" />
      <form class="mt-6 space-y-5" @submit.prevent="submitCode">
        <UFormField :label="$t('signin.codeLabel')" name="code">
          <div dir="ltr" class="flex justify-center">
            <UPinInput v-model="code" :length="6" type="number" otp size="xl" autofocus :aria-label="$t('signin.codeLabel')" @complete="submitCode" />
          </div>
        </UFormField>
        <UButton type="submit" block size="lg" :loading="busy" :disabled="code.join('').length !== 6">{{ $t('signin.codeSubmit') }}</UButton>
      </form>
      <div class="mt-5 text-center">
        <UButton variant="link" color="neutral" size="sm" @click="restart">{{ $t('signin.useOther') }}</UButton>
      </div>
    </template>
  </div>
</template>
