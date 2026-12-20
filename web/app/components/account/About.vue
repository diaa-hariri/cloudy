<script setup lang="ts">
import { intlLocale } from '~~/i18n/plurals'

// Help & Support, privacy and versions for every user (the iPhone's Settings › Help & Support and About).
// The official website has English and French pages; Arabic gets the English ones and says so.
const SUPPORT_EMAIL = 'diaa@hariri.ch'
const { t, locale } = useI18n()
const { discovery, load } = useDiscovery()
onMounted(load)

const site = computed(() => (locale.value === 'fr' ? 'fr' : 'en'))
const otherLanguage = computed(() => site.value !== locale.value)
const base = computed(() => `https://cloudy.hariri.ch/${site.value}/`)
const browser = import.meta.client ? navigator.userAgent : ''
// The message carries the versions only: nothing about the person, their account or their server address.
const mail = computed(() => {
  const body = `\n\n—\n${t('brand.name')} ${discovery.value?.version ?? ''}\n${browser}`
  return `mailto:${SUPPORT_EMAIL}?subject=${encodeURIComponent(t('about.mailSubject'))}&body=${encodeURIComponent(body)}`
})
const links = computed(() => [
  { id: 'help', icon: 'i-lucide-life-buoy', href: `${base.value}support/`, external: true },
  { id: 'contact', icon: 'i-lucide-mail', href: mail.value, external: false },
  { id: 'privacy', icon: 'i-lucide-hand', href: `${base.value}privacy/`, external: true },
  { id: 'website', icon: 'i-lucide-globe', href: base.value, external: true },
])
const year = new Intl.DateTimeFormat(intlLocale(locale.value), { year: 'numeric' }).format(new Date())
</script>

<template>
  <div class="space-y-6">
    <AccountSection :title="$t('about.supportTitle')" :description="otherLanguage ? $t('about.englishSite') : undefined">
      <ul class="divide-y divide-(--ui-border)">
        <li v-for="l in links" :key="l.id">
          <a
            :href="l.href"
            :target="l.external ? '_blank' : undefined"
            :rel="l.external ? 'noopener noreferrer' : undefined"
            class="flex min-h-12 items-center gap-4 rounded-control py-3 text-(--ui-text) hover:text-(--ui-text-highlighted) focus-visible:outline-2 focus-visible:outline-(--ui-primary)"
          >
            <UIcon :name="l.icon" class="size-5 shrink-0 text-(--cloudy-icon)" />
            <span class="flex-1">
              <span class="block text-[15px] font-medium">{{ $t(`about.links.${l.id}`) }}</span>
              <span class="block text-sm text-(--ui-text-dimmed)">{{ $t(`about.hints.${l.id}`) }}</span>
            </span>
            <UIcon :name="l.external ? 'i-lucide-external-link' : 'i-lucide-chevron-right'" class="size-4 shrink-0 text-(--ui-text-dimmed) rtl:-scale-x-100" />
            <span v-if="l.external" class="sr-only">{{ $t('about.newTab') }}</span>
          </a>
        </li>
      </ul>
    </AccountSection>
    <AccountSection :title="$t('about.privacyTitle')">
      <ul class="space-y-3 text-[15px] text-(--ui-text)">
        <li v-for="p in ['server', 'tracking', 'ai']" :key="p" class="flex gap-3">
          <UIcon name="i-lucide-shield-check" class="mt-0.5 size-5 shrink-0 text-(--ui-success)" />
          <span>{{ $t(`about.privacy.${p}`) }}</span>
        </li>
      </ul>
    </AccountSection>
    <AccountSection :title="$t('about.title')" :description="$t('about.tagline')">
      <dl class="grid grid-cols-[auto_1fr] gap-x-6 gap-y-2 text-[15px]">
        <dt class="text-(--ui-text-dimmed)">{{ $t('about.serverVersion') }}</dt>
        <dd class="font-medium text-(--ui-text-highlighted)" dir="ltr">
          <USkeleton v-if="!discovery" class="h-5 w-24" />
          <template v-else>{{ discovery.version }}</template>
        </dd>
      </dl>
      <p class="mt-4 text-sm text-(--ui-text-dimmed)">© {{ year }} {{ $t('brand.name') }}</p>
    </AccountSection>
  </div>
</template>
