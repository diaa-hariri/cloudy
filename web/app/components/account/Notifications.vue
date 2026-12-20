<script setup lang="ts">
import type { NotificationCategory } from '~/utils/types'

// Notification settings (design 75-parametres-notifications): which categories appear in the centre.
// Security notices cannot be switched off. E-mail notifications need outgoing mail, which this server
// does not send (cloudy_core.mail): the page says so instead of offering switches that would do nothing.
const { t } = useI18n()
const api = useApi()
const toast = useToast()
// `available`: categories that can receive something today (older servers do not send it: all of them).
const prefs = ref<{ categories: Record<NotificationCategory, boolean>; always_on: string[]; available?: NotificationCategory[] } | null>(null)
const failed = ref(false)
const CATS: { id: NotificationCategory; icon: string }[] = [
  { id: 'transfers', icon: 'i-lucide-cloud-check' },
  { id: 'sharing', icon: 'i-lucide-users-round' },
  { id: 'memories', icon: 'i-lucide-sparkles' },
  { id: 'processing', icon: 'i-lucide-cpu' },
  { id: 'storage', icon: 'i-lucide-hard-drive' },
  { id: 'security', icon: 'i-lucide-shield' },
  { id: 'system', icon: 'i-lucide-settings' },
]
const shown = computed(() => CATS.filter((c) => !prefs.value?.available || prefs.value.available.includes(c.id)))
onMounted(async () => {
  try {
    prefs.value = await api.get('/notifications/preferences')
  } catch {
    failed.value = true
  }
})
async function set(id: NotificationCategory, on: boolean) {
  if (!prefs.value) return
  const before = prefs.value.categories[id]
  prefs.value.categories[id] = on
  try {
    prefs.value = await api.patch('/notifications/preferences', { categories: { [id]: on } })
  } catch {
    if (prefs.value) prefs.value.categories[id] = before
    toast.add({ color: 'error', title: t('common.failed') })
  }
}
</script>

<template>
  <div class="space-y-6">
    <AccountSection :title="$t('notifications.settingsTitle')" :description="$t('notifications.settingsText')">
      <UAlert v-if="failed" color="error" variant="subtle" :title="$t('common.loadFailed')" />
      <div v-else-if="!prefs" class="space-y-3"><USkeleton v-for="i in 4" :key="i" class="h-12" /></div>
      <ul v-else class="divide-y divide-(--ui-border)">
        <li v-for="c in shown" :key="c.id" class="flex items-center gap-4 py-3">
          <UIcon :name="c.icon" class="size-5 shrink-0 text-(--cloudy-icon)" />
          <USwitch
            class="flex-1"
            :model-value="prefs.categories[c.id]"
            :disabled="prefs.always_on.includes(c.id)"
            :label="$t(`notifications.categories.${c.id}`)"
            :description="prefs.always_on.includes(c.id) ? $t('notifications.alwaysOn') : $t(`notifications.categoryHints.${c.id}`)"
            @update:model-value="(v: boolean) => set(c.id, v)"
          />
        </li>
      </ul>
    </AccountSection>
    <AccountSection :title="$t('notifications.emailTitle')">
      <p class="text-sm text-(--ui-text-muted)">{{ $t('notifications.emailText') }}</p>
    </AccountSection>
  </div>
</template>
