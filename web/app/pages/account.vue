<script setup lang="ts">
import type { Account } from '~/utils/types'

definePageMeta({ layout: 'app' })
const { t } = useI18n()
useHead({ title: () => t('account.title') })
const route = useRoute()
const api = useApi()
const errorText = useErrorText()

const account = ref<Account | null>(null)
const loadError = ref('')
// Design 70: the sections in a vertical list beside the page (a scrolling row on phones); each is a URL.
const TABS = ['profile', 'security', 'devices', 'preferences', 'notifications', 'links', 'about'] as const
type Tab = (typeof TABS)[number]
const items = computed<{ value: Tab; label: string; icon: string }[]>(() => [
  { value: 'profile', label: t('account.tabs.profile'), icon: 'i-lucide-user-round' },
  { value: 'security', label: t('account.tabs.security'), icon: 'i-lucide-shield' },
  { value: 'devices', label: t('account.tabs.devices'), icon: 'i-lucide-monitor-smartphone' },
  { value: 'preferences', label: t('account.tabs.preferences'), icon: 'i-lucide-sun-moon' },
  { value: 'notifications', label: t('account.tabs.notifications'), icon: 'i-lucide-bell' },
  { value: 'links', label: t('shareLinks.title'), icon: 'i-lucide-link' },
  { value: 'about', label: t('account.tabs.about'), icon: 'i-lucide-info' },
])
const tab = computed<Tab>(() => (TABS.includes(route.query.tab as never) ? (route.query.tab as Tab) : 'profile'))
const current = computed(() => items.value.find((i) => i.value === tab.value)!)

async function load() {
  loadError.value = ''
  try {
    account.value = await api.get<Account>('/account')
  } catch (e) {
    loadError.value = errorText(e)
  }
}
onMounted(load)
</script>

<template>
  <HomeFrame :back="{ to: '/', label: $t('shell.home') }">
    <h1 class="font-title text-[28px] font-semibold leading-tight tracking-[-0.025em] text-(--ui-text-highlighted) sm:text-[34px]">{{ $t('account.heading') }}</h1>
    <p class="mt-1 text-[14.5px] text-(--ui-text-dimmed)">{{ $t('account.subtitle') }}</p>
    <UAlert v-if="loadError" class="mt-6" color="error" variant="subtle" :title="loadError" :actions="[{ label: $t('common.retry'), onClick: load }]" />
    <div v-else-if="!account" class="mt-8 space-y-3">
      <USkeleton class="h-10 w-full max-w-md" />
      <USkeleton class="h-40 w-full" />
    </div>
    <div v-else class="mt-6 flex flex-col gap-6 lg:flex-row lg:items-start">
      <nav class="-mx-1 flex shrink-0 gap-1 overflow-x-auto px-1 pb-1 lg:sticky lg:top-[calc(var(--cloudy-topbar)+1.5rem)] lg:w-[230px] lg:flex-col lg:overflow-visible lg:p-0" :aria-label="$t('account.sections')">
        <NuxtLink
          v-for="i in items"
          :key="i.value"
          :to="{ query: { tab: i.value } }"
          replace
          class="flex h-11 shrink-0 items-center gap-3 rounded-control px-3.5 text-[15px] font-medium whitespace-nowrap transition-colors"
          :class="tab === i.value ? 'bg-(--ui-primary) text-(--ui-text-inverted) shadow-[0_6px_16px_var(--cloudy-shadow)]' : 'text-(--ui-text) hover:bg-(--ui-bg-elevated)'"
          :aria-current="tab === i.value ? 'page' : undefined"
        >
          <UIcon :name="i.icon" class="size-[18px] shrink-0" :class="tab === i.value ? '' : 'text-(--cloudy-icon)'" />
          {{ i.label }}
        </NuxtLink>
      </nav>
      <div class="min-w-0 flex-1 space-y-6" role="region" :aria-label="current.label">
        <template v-if="tab === 'profile'">
          <AccountProfile :account="account" @updated="account = $event" />
          <AccountDeleteAccount :account="account" />
        </template>
        <AccountPreferences v-else-if="tab === 'preferences'" :account="account" @updated="account = $event" />
        <AccountSecurity v-else-if="tab === 'security'" :account="account" @changed="load" />
        <AccountNotifications v-else-if="tab === 'notifications'" />
        <AccountLinks v-else-if="tab === 'links'" />
        <AccountAbout v-else-if="tab === 'about'" />
        <template v-else>
          <AccountDevices />
          <AccountDeviceLibraries v-if="account.apps.lens" />
        </template>
      </div>
    </div>
  </HomeFrame>
</template>
