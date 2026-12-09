<script setup lang="ts">
import { ApiProblem } from '~/utils/problem'

// Consent for a native app (OAuth 2.0 authorization code with PKCE). Reached signed in, so sign-in
// policy and two-factor authentication apply; the server checks the client and redirect first.
definePageMeta({ layout: 'auth' })
const route = useRoute()
const api = useApi()
const { session } = useSession()
const { t } = useI18n()
useHead({ title: () => t('oauth.title') })

const q = computed(() => Object.fromEntries(Object.entries(route.query).map(([k, v]) => [k, String(v ?? '')])))
const client = ref<{ client_id: string; client_name: string } | null>(null)
const problem = ref('')
const busy = ref(false)

onMounted(async () => {
  try {
    const params = new URLSearchParams(q.value)
    client.value = await api.get(`/oauth/authorize?${params}`)
  } catch (e) {
    problem.value = e instanceof ApiProblem ? String((e.extra as { error_description?: string }).error_description || e.title) : t('common.unavailable')
  }
})

function back(params: Record<string, string>) {
  const url = new URL(q.value.redirect_uri!)
  for (const [k, v] of Object.entries(params)) url.searchParams.set(k, v)
  window.location.href = url.toString()
}
async function allow() {
  busy.value = true
  try {
    const { redirect_to } = await api.post<{ redirect_to: string }>('/oauth/authorize', {
      client_id: q.value.client_id,
      redirect_uri: q.value.redirect_uri,
      code_challenge: q.value.code_challenge,
      code_challenge_method: q.value.code_challenge_method,
      ...(q.value.state ? { state: q.value.state } : {}),
      ...(q.value.device_name ? { device_name: q.value.device_name.slice(0, 80) } : {}),
    })
    window.location.href = redirect_to
  } catch (e) {
    problem.value = e instanceof ApiProblem ? e.title : t('common.unavailable')
    busy.value = false
  }
}
function deny() {
  back({ error: 'access_denied', ...(q.value.state ? { state: q.value.state } : {}) })
}
</script>

<template>
  <div>
    <h1 class="text-xl font-semibold text-(--ui-text-highlighted)">{{ $t('oauth.title') }}</h1>
    <div v-if="problem" class="mt-4">
      <UAlert color="error" variant="subtle" icon="i-lucide-circle-alert" :title="$t('oauth.invalid')" :description="problem" />
    </div>
    <div v-else-if="!client" class="mt-6 flex justify-center" role="status"><UIcon name="i-lucide-loader-circle" class="size-6 animate-spin text-(--ui-text-muted)" /></div>
    <template v-else>
      <p class="mt-3 text-sm text-(--ui-text)">{{ $t('oauth.ask', { app: client.client_name }) }}</p>
      <ul class="mt-4 space-y-2 text-sm text-(--ui-text-muted)">
        <li class="flex gap-2"><UIcon name="i-lucide-user" class="mt-0.5 size-4 shrink-0" />{{ $t('oauth.as', { name: session?.user.full_name || session?.user.email || '' }) }}</li>
        <li v-if="q.device_name" class="flex gap-2"><UIcon name="i-lucide-smartphone" class="mt-0.5 size-4 shrink-0" />{{ q.device_name }}</li>
        <li class="flex gap-2"><UIcon name="i-lucide-shield-check" class="mt-0.5 size-4 shrink-0" />{{ $t('oauth.revocable') }}</li>
      </ul>
      <div class="mt-6 flex gap-2">
        <UButton color="neutral" variant="outline" class="flex-1 justify-center" @click="deny">{{ $t('oauth.deny') }}</UButton>
        <UButton class="flex-1 justify-center" :loading="busy" @click="allow">{{ $t('oauth.allow') }}</UButton>
      </div>
    </template>
  </div>
</template>
