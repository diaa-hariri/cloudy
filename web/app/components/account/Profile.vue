<script setup lang="ts">
import type { Account } from '~/utils/types'

const props = defineProps<{ account: Account }>()
const emit = defineEmits<{ updated: [Account] }>()
const { t } = useI18n()
const api = useApi()
const toast = useToast()
const errorText = useErrorText()
const { load } = useSession()

const fullName = ref(props.account.full_name)
const initials = computed(() =>
  (props.account.full_name || props.account.email)
    .split(/\s+/)
    .map((w) => w[0])
    .slice(0, 2)
    .join('')
    .toUpperCase(),
)
const busy = ref(false)
const error = ref('')

async function save() {
  busy.value = true
  error.value = ''
  try {
    emit('updated', await api.patch<Account>('/account', { full_name: fullName.value.trim() }))
    await load()
    toast.add({ title: t('common.saved'), color: 'success', icon: 'i-lucide-circle-check' })
  } catch (e) {
    error.value = errorText(e)
  } finally {
    busy.value = false
  }
}
</script>

<template>
  <AccountSection :title="$t('account.tabs.profile')" :description="$t('account.profileHint')" wide>
    <form class="space-y-5" @submit.prevent="save">
      <div class="flex items-center gap-4">
        <span class="grid size-16 shrink-0 place-items-center rounded-full bg-(image:--cloudy-avatar-gradient) font-title text-xl font-semibold text-white shadow-[0_8px_20px_var(--cloudy-shadow)]" aria-hidden="true">{{ initials }}</span>
        <span class="min-w-0">
          <span class="block truncate font-semibold text-(--ui-text-highlighted)">{{ account.full_name }}</span>
          <span class="block truncate text-sm text-(--ui-text-muted)" dir="ltr">{{ account.email }}</span>
        </span>
      </div>
      <div class="grid gap-4 md:grid-cols-2">
        <UFormField :label="$t('account.fullName')" name="full_name" required :error="error || undefined">
          <UInput v-model="fullName" size="xl" autocomplete="name" maxlength="140" required class="w-full" />
        </UFormField>
        <UFormField :label="$t('common.email')" :help="$t('account.emailHelp')" name="email">
          <UInput :model-value="account.email" size="xl" disabled class="w-full" dir="ltr" />
        </UFormField>
      </div>
      <div class="flex justify-end">
        <UButton type="submit" size="lg" class="rounded-control px-5" :loading="busy" :disabled="!fullName.trim() || fullName.trim() === account.full_name">{{ $t('common.save') }}</UButton>
      </div>
    </form>
  </AccountSection>
</template>
