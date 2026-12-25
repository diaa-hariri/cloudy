<script setup lang="ts">
import type { NavItem } from '~/utils/types'

defineProps<{ error?: string | null; needsTwoFactor?: boolean }>()
const { t } = useI18n()
const items = computed<NavItem[]>(() => [
  { label: t('admin.nav.overview'), icon: 'i-lucide-layout-dashboard', to: '/admin', exact: true, section: t('shell.sections.server') },
  { label: t('admin.nav.users'), icon: 'i-lucide-users', to: '/admin/users' },
  { label: t('admin.nav.invitations'), icon: 'i-lucide-mail-plus', to: '/admin/invitations' },
  { label: t('admin.nav.storage'), icon: 'i-lucide-hard-drive', to: '/admin/storage' },
  { label: t('admin.nav.transfers'), icon: 'i-lucide-arrow-up-down', to: '/admin/transfers', section: t('shell.sections.services') },
  { label: t('admin.nav.media'), icon: 'i-lucide-images', to: '/admin/media' },
  { label: t('admin.nav.imports'), icon: 'i-lucide-hard-drive-download', to: '/admin/imports' },
  { label: t('admin.nav.scanners'), icon: 'i-lucide-scan-line', to: '/admin/scanners' },
  { label: t('admin.nav.faces'), icon: 'i-lucide-scan-face', to: '/admin/faces' },
  { label: t('admin.nav.search'), icon: 'i-lucide-sparkles', to: '/admin/search' },
  { label: t('admin.nav.organizer'), icon: 'i-lucide-wand-sparkles', to: '/admin/organizer' },
  { label: t('admin.nav.translation'), icon: 'i-lucide-languages', to: '/admin/translation' },
  { label: t('admin.nav.system'), icon: 'i-lucide-server', to: '/admin/system' },
  { label: t('admin.nav.maintenance'), icon: 'i-lucide-wrench', to: '/admin/maintenance' },
  { label: t('admin.nav.settings'), icon: 'i-lucide-sliders-horizontal', to: '/admin/settings', section: t('shell.sections.configuration') },
  { label: t('admin.nav.agenda'), icon: 'i-lucide-calendar-days', to: '/admin/agenda' },
  { label: t('admin.nav.audit'), icon: 'i-lucide-scroll-text', to: '/admin/audit' },
])
</script>

<template>
  <AppFrame :title="$t('nav.admin')" icon="i-lucide-shield-check" :items="items">
    <template #toolbar><slot name="toolbar" /></template>
    <template v-if="$slots.actions" #actions><slot name="actions" /></template>
    <div>
      <UAlert
        v-if="needsTwoFactor"
        color="warning"
        variant="subtle"
        icon="i-lucide-shield-alert"
        :title="$t('admin.twoFactorTitle')"
        :description="$t('admin.twoFactorBody')"
        :actions="[{ label: $t('account.enable'), to: '/account?tab=security' }]"
      />
      <UAlert v-else-if="error" color="error" variant="subtle" icon="i-lucide-circle-alert" :title="error" />
      <slot v-else />
    </div>
  </AppFrame>
</template>
