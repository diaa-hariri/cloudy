<script setup lang="ts">
import { fragmentToken } from '~/utils/navigation'

// Shared screen for single-use e-mail links that end in choosing a password: invitation,
// activation and e-mail verification. The token is read from the fragment and removed at once.
const props = defineProps<{
  kind: 'invite' | 'activate' | 'verify'
  checkPath: string
  completePath: string
  askName?: boolean
}>()

const { t } = useI18n()
const api = useApi()
const errorText = useErrorText()

const token = ref<string | null>(null)
const state = ref<'checking' | 'ready' | 'invalid' | 'closed' | 'done'>('checking')
const info = ref<{ email: string; full_name?: string | null; server_name?: string; apps?: Record<string, boolean> }>({ email: '' })
const fullName = ref('')
const password = ref('')
const confirm = ref('')
const busy = ref(false)
const error = ref('')

onMounted(async () => {
  token.value = fragmentToken()
  history.replaceState(null, '', window.location.pathname)
  if (!token.value) return (state.value = 'invalid')
  try {
    info.value = await api.post('/' + props.checkPath, { token: token.value })
    fullName.value = info.value.full_name || ''
    state.value = 'ready'
  } catch (e) {
    state.value = (e as { code?: string }).code === 'registration_closed' ? 'closed' : 'invalid'
  }
})

const apps = computed(() =>
  Object.entries(info.value.apps || {})
    .filter(([, on]) => on)
    .map(([id]) => t(`apps.${id}.name`)),
)

async function submit() {
  error.value = ''
  if (password.value !== confirm.value) return (error.value = t('reset.mismatch'))
  busy.value = true
  try {
    const body: Record<string, string> = { token: token.value!, password: password.value }
    if (props.askName) body.full_name = fullName.value.trim()
    await api.post('/' + props.completePath, body)
    password.value = confirm.value = ''
    state.value = 'done'
  } catch (e) {
    error.value = errorText(e, {
      link_invalid: t('reset.invalid'),
      account_exists: t('links.accountExists'),
      registration_closed: t('links.closed'),
    })
  } finally {
    busy.value = false
  }
}
</script>

<template>
  <div>
    <h1 class="text-2xl font-semibold text-(--ui-text-highlighted)">{{ $t(`links.${kind}.title`) }}</h1>
    <div v-if="state === 'checking'" class="mt-6 flex justify-center" role="status">
      <UIcon name="i-lucide-loader-circle" class="size-6 animate-spin text-(--ui-text-muted)" />
      <span class="sr-only">{{ $t('common.loading') }}</span>
    </div>
    <template v-else-if="state === 'invalid' || state === 'closed'">
      <UAlert class="mt-5" color="warning" variant="subtle" icon="i-lucide-link-2-off" :title="state === 'closed' ? $t('links.closed') : $t('links.invalid')" />
      <UButton to="/signin" block size="lg" class="mt-6">{{ $t('recover.backToSignin') }}</UButton>
    </template>
    <template v-else-if="state === 'ready'">
      <p class="mt-1.5 text-sm text-(--ui-text-muted)">
        {{ $t(`links.${kind}.subtitle`, { email: info.email, server: info.server_name || $t('brand.name') }) }}
      </p>
      <p v-if="apps.length" class="mt-3 flex flex-wrap gap-1.5">
        <UBadge v-for="a in apps" :key="a" color="primary" variant="subtle">{{ a }}</UBadge>
      </p>
      <UAlert v-if="error" class="mt-5" color="error" variant="subtle" icon="i-lucide-circle-alert" :title="error" role="alert" />
      <form class="mt-6 space-y-4" @submit.prevent="submit">
        <input type="email" :value="info.email" autocomplete="username" class="hidden" aria-hidden="true" tabindex="-1" readonly>
        <UFormField v-if="askName" :label="$t('account.fullName')" name="full_name" required>
          <UInput v-model="fullName" autocomplete="name" class="w-full" maxlength="140" />
        </UFormField>
        <UFormField :label="$t('reset.newPassword')" :help="$t('password.hint')" name="password" required>
          <PasswordInput v-model="password" autocomplete="new-password" />
        </UFormField>
        <UFormField :label="$t('reset.confirm')" name="confirm" required>
          <PasswordInput v-model="confirm" autocomplete="new-password" />
        </UFormField>
        <UButton type="submit" block size="lg" :loading="busy" :disabled="!password || !confirm || (askName && !fullName.trim())">
          {{ $t(`links.${kind}.submit`) }}
        </UButton>
      </form>
    </template>
    <template v-else>
      <UAlert class="mt-5" color="success" variant="subtle" icon="i-lucide-circle-check" :title="$t(`links.${kind}.done`)" role="status" />
      <UButton :to="{ path: '/signin', query: { email: info.email } }" block size="lg" class="mt-6">{{ $t('signin.submit') }}</UButton>
    </template>
  </div>
</template>
