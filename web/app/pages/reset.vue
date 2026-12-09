<script setup lang="ts">
import { fragmentToken } from '~/utils/navigation'

definePageMeta({ layout: 'auth', guest: true })
const { t } = useI18n()
useHead({ title: () => t('reset.title') })
const api = useApi()
const errorText = useErrorText()

const token = ref<string | null>(null)
const email = ref('')
const state = ref<'checking' | 'ready' | 'invalid' | 'done'>('checking')
const password = ref('')
const confirm = ref('')
const busy = ref(false)
const error = ref('')

onMounted(async () => {
  token.value = fragmentToken()
  // Remove the token from the address bar and history as soon as it has been read.
  history.replaceState(null, '', window.location.pathname)
  if (!token.value) return (state.value = 'invalid')
  try {
    const answer = await api.post<{ email: string }>('/auth/recovery/check', { token: token.value })
    email.value = answer.email
    state.value = 'ready'
  } catch {
    state.value = 'invalid'
  }
})

async function submit() {
  error.value = ''
  if (password.value !== confirm.value) return (error.value = t('reset.mismatch'))
  busy.value = true
  try {
    await api.post('/auth/recovery/complete', { token: token.value, password: password.value })
    state.value = 'done'
    password.value = confirm.value = ''
  } catch (e) {
    error.value = errorText(e, { link_invalid: t('reset.invalid') })
  } finally {
    busy.value = false
  }
}
</script>

<template>
  <div>
    <h1 class="text-2xl font-semibold text-(--ui-text-highlighted)">{{ $t('reset.title') }}</h1>
    <div v-if="state === 'checking'" class="mt-6 flex justify-center" role="status">
      <UIcon name="i-lucide-loader-circle" class="size-6 animate-spin text-(--ui-text-muted)" />
      <span class="sr-only">{{ $t('common.loading') }}</span>
    </div>
    <template v-else-if="state === 'invalid'">
      <UAlert class="mt-5" color="warning" variant="subtle" icon="i-lucide-link-2-off" :title="$t('reset.invalid')" />
      <UButton to="/recover" block size="lg" class="mt-6">{{ $t('reset.requestNew') }}</UButton>
    </template>
    <template v-else-if="state === 'ready'">
      <p class="mt-1.5 text-sm text-(--ui-text-muted)">{{ $t('reset.subtitle', { email }) }}</p>
      <UAlert v-if="error" class="mt-5" color="error" variant="subtle" icon="i-lucide-circle-alert" :title="error" role="alert" />
      <form class="mt-6 space-y-4" @submit.prevent="submit">
        <input type="email" :value="email" autocomplete="username" class="hidden" aria-hidden="true" tabindex="-1" readonly>
        <UFormField :label="$t('reset.newPassword')" :help="$t('password.hint')" name="password" required>
          <PasswordInput v-model="password" autocomplete="new-password" />
        </UFormField>
        <UFormField :label="$t('reset.confirm')" name="confirm" required>
          <PasswordInput v-model="confirm" autocomplete="new-password" />
        </UFormField>
        <UButton type="submit" block size="lg" :loading="busy" :disabled="!password || !confirm">{{ $t('reset.submit') }}</UButton>
      </form>
    </template>
    <template v-else>
      <UAlert class="mt-5" color="success" variant="subtle" icon="i-lucide-circle-check" :title="$t('reset.done')" role="status" />
      <UButton to="/signin" block size="lg" class="mt-6">{{ $t('signin.submit') }}</UButton>
    </template>
  </div>
</template>
