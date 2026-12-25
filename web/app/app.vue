<script setup lang="ts">
import { ar, en, fr } from '@nuxt/ui/locale'
import type { Account } from '~/utils/types'

const { locale, locales, t } = useI18n()
const dir = computed(() => locales.value.find((l) => l.code === locale.value)?.dir ?? 'ltr')
const uiLocale = computed(() => ({ en, fr, ar })[locale.value as 'en' | 'fr' | 'ar'] ?? en)

useHead({
  htmlAttrs: { lang: locale, dir },
  titleTemplate: (title) => (title ? `${title} · ${t('brand.name')}` : t('brand.name')),
})

// A dialog or side panel hides the rest of the page from screen readers, but not live regions. Messages with Undo stay
// reachable while one is open; "off" adds no second announcement.
onMounted(() => nextTick(() => document.querySelector('[role=region] > ol[data-slot=viewport]')?.setAttribute('aria-live', 'off')))

// After sign-in (or on load with a session) the account's theme and language win over local defaults.
const { session } = useSession()
const api = useApi()
const preferences = useAccountPreferences()
watch(
  () => session.value?.user.id,
  async (id) => {
    if (!id) return
    try {
      await preferences.apply((await api.get<Account>('/account')).preferences)
    } catch {
      // Preferences are cosmetic; the page works without them.
    }
  },
  { immediate: true },
)
</script>

<template>
  <UApp :locale="uiLocale" :toaster="{ position: 'bottom-center' }" :tooltip="{ delayDuration: 300 }">
    <NuxtLayout>
      <NuxtPage />
    </NuxtLayout>
    <!-- Controls fixed to the window that belong to a page's gallery (the Lens month column): outside the
         animated pages, inside the app's stacking context (main.css), below dialogs, menus and toasts. -->
    <div id="cloudy-gallery-layer" />
  </UApp>
</template>
