<script setup lang="ts">
import type { Account } from '~/utils/types'

// "Delete my account" (Settings > Profile), as described on the public account deletion page: confirmed
// with the password (and the 2FA code when 2FA is on); the account is disabled at once and its data is
// deleted after 7 days, during which an administrator can still cancel.
const props = defineProps<{ account: Account }>()
const { t } = useI18n()
const api = useApi()
const errorText = useErrorText()
const { session } = useSession()
const open = ref(false)
const password = ref('')
const code = ref('')
const understood = ref(false)
const busy = ref(false)
const error = ref('')
watch(open, () => {
  password.value = ''
  code.value = ''
  understood.value = false
  error.value = ''
})

async function confirm() {
  busy.value = true
  error.value = ''
  try {
    await api.post('/account/deletion', { password: password.value, ...(props.account.two_factor ? { code: code.value } : {}) })
    session.value = null
    await navigateTo({ path: '/signin', query: { account_deleted: '1' } })
  } catch (e) {
    error.value = errorText(e, {
      wrong_password: t('account.deletion.wrongPassword'),
      invalid_code: t('account.deletion.wrongCode'),
      last_admin: t('account.deletion.lastAdmin'),
    })
  } finally {
    busy.value = false
  }
}
</script>

<template>
  <AccountSection :title="$t('account.deletion.title')" :description="$t('account.deletion.description')">
    <UButton color="error" variant="soft" icon="i-lucide-user-x" @click="open = true">{{ $t('account.deletion.button') }}</UButton>
    <UModal v-model:open="open" :title="$t('account.deletion.confirmTitle')">
      <template #body>
        <form id="delete-account" class="space-y-4" @submit.prevent="confirm">
          <ul class="list-disc space-y-1 ps-5 text-sm text-(--ui-text-muted)">
            <li>{{ $t('account.deletion.point1') }}</li>
            <li>{{ $t('account.deletion.point2') }}</li>
            <li>{{ $t('account.deletion.point3') }}</li>
          </ul>
          <UFormField :label="$t('account.currentPassword')" name="password" required>
            <PasswordInput v-model="password" autocomplete="current-password" class="w-full" />
          </UFormField>
          <UFormField v-if="account.two_factor" :label="$t('account.deletion.code')" name="code" required>
            <UInput v-model="code" inputmode="numeric" autocomplete="one-time-code" maxlength="12" class="w-full" dir="ltr" />
          </UFormField>
          <UCheckbox v-model="understood" :label="$t('account.deletion.understood')" />
          <UAlert v-if="error" color="error" variant="subtle" icon="i-lucide-circle-alert" :title="error" />
        </form>
      </template>
      <template #footer>
        <div class="flex w-full justify-end gap-2">
          <UButton color="neutral" variant="ghost" @click="open = false">{{ $t('common.cancel') }}</UButton>
          <UButton
            type="submit"
            form="delete-account"
            color="error"
            :loading="busy"
            :disabled="!understood || !password || (account.two_factor && !code.trim())"
          >{{ $t('account.deletion.confirm') }}</UButton>
        </div>
      </template>
    </UModal>
  </AccountSection>
</template>
