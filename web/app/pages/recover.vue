<script setup lang="ts">
definePageMeta({ layout: 'auth', guest: true })
const { t } = useI18n()
useHead({ title: () => t('recover.title') })
const api = useApi()
const errorText = useErrorText()

const email = ref('')
const sentTo = ref<string | null>(null)
const busy = ref(false)
const error = ref('')

async function submit() {
  busy.value = true
  error.value = ''
  try {
    // Always 202: the answer never reveals whether the address has an account.
    await api.post('/auth/recovery', { email: email.value.trim() })
    sentTo.value = email.value.trim()
  } catch (e) {
    error.value = errorText(e, { validation_error: t('signin.invalid') })
  } finally {
    busy.value = false
  }
}
</script>

<template>
  <div>
    <template v-if="!sentTo">
      <h1 class="text-2xl font-semibold text-(--ui-text-highlighted)">{{ $t('recover.title') }}</h1>
      <p class="mt-1.5 text-sm text-(--ui-text-muted)">{{ $t('recover.subtitle') }}</p>
      <UAlert v-if="error" class="mt-5" color="error" variant="subtle" icon="i-lucide-circle-alert" :title="error" role="alert" />
      <form class="mt-6 space-y-4" @submit.prevent="submit">
        <UFormField :label="$t('common.email')" name="email" required>
          <UInput v-model="email" type="email" autocomplete="username" inputmode="email" required autofocus class="w-full" size="lg" />
        </UFormField>
        <UButton type="submit" block size="lg" :loading="busy" :disabled="!email">{{ $t('recover.submit') }}</UButton>
      </form>
    </template>
    <template v-else>
      <div class="flex size-11 items-center justify-center rounded-full bg-(--ui-color-primary-50) dark:bg-(--ui-color-primary-950)">
        <UIcon name="i-lucide-mail-check" class="size-6 text-(--ui-primary)" />
      </div>
      <h1 class="mt-4 text-2xl font-semibold text-(--ui-text-highlighted)">{{ $t('recover.sentTitle') }}</h1>
      <p class="mt-1.5 text-sm text-(--ui-text-muted)" role="status">{{ $t('recover.sent', { email: sentTo }) }}</p>
    </template>
    <div class="mt-6 text-center">
      <ULink to="/signin" class="text-sm font-medium text-(--ui-primary) hover:underline">{{ $t('recover.backToSignin') }}</ULink>
    </div>
  </div>
</template>
