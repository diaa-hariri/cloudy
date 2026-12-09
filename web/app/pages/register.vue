<script setup lang="ts">
definePageMeta({ layout: 'auth', guest: true, guestOnly: true })
const { t } = useI18n()
useHead({ title: () => t('register.title') })
const api = useApi()
const errorText = useErrorText()

const open = ref<boolean | null>(null)
const email = ref('')
const fullName = ref('')
const sent = ref(false)
const busy = ref(false)
const error = ref('')

onMounted(async () => {
  try {
    const d = await api.get<{ registration: { open: boolean } }>('/discovery')
    open.value = d.registration.open
  } catch {
    open.value = false
  }
})

async function submit() {
  busy.value = true
  error.value = ''
  try {
    await api.post('/auth/register', { email: email.value.trim(), full_name: fullName.value.trim() })
    sent.value = true
  } catch (e) {
    error.value = errorText(e, { registration_closed: t('links.closed') })
  } finally {
    busy.value = false
  }
}
</script>

<template>
  <div>
    <h1 class="text-2xl font-semibold text-(--ui-text-highlighted)">{{ sent ? $t('recover.sentTitle') : $t('register.title') }}</h1>
    <div v-if="open === null" class="mt-6 flex justify-center" role="status">
      <UIcon name="i-lucide-loader-circle" class="size-6 animate-spin text-(--ui-text-muted)" />
    </div>
    <UAlert v-else-if="!open" class="mt-5" color="neutral" variant="subtle" icon="i-lucide-lock" :title="$t('links.closed')" :description="$t('register.closedHelp')" />
    <template v-else-if="sent">
      <p class="mt-3 text-sm text-(--ui-text-muted)">{{ $t('register.sent', { email }) }}</p>
    </template>
    <template v-else>
      <p class="mt-1.5 text-sm text-(--ui-text-muted)">{{ $t('register.subtitle') }}</p>
      <UAlert v-if="error" class="mt-5" color="error" variant="subtle" icon="i-lucide-circle-alert" :title="error" role="alert" />
      <form class="mt-6 space-y-4" @submit.prevent="submit">
        <UFormField :label="$t('account.fullName')" name="full_name" required>
          <UInput v-model="fullName" autocomplete="name" class="w-full" maxlength="140" />
        </UFormField>
        <UFormField :label="$t('common.email')" name="email" required>
          <UInput v-model="email" type="email" autocomplete="email" class="w-full" />
        </UFormField>
        <UButton type="submit" block size="lg" :loading="busy" :disabled="!email.trim() || !fullName.trim()">{{ $t('register.submit') }}</UButton>
      </form>
    </template>
    <UButton to="/signin" variant="link" color="neutral" block class="mt-4">{{ $t('recover.backToSignin') }}</UButton>
  </div>
</template>
