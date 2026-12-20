<script setup lang="ts">
import type { NavItem } from '~/utils/types'

const props = defineProps<{ back?: { to: string; label: string }; selecting?: boolean }>()
// Cloudy's own space (Home, Storage and Settings). Settings open from the account menu, as in design 06 and 07.
const { t } = useI18n()
const { session } = useSession()
const f = useFormat()
const counts = useAppCounts()
onMounted(() => counts.refresh())
// Lens counts its photos and videos, Drive the items in My Drive (design 06-accueil).
const badge = (id: 'lens' | 'drive') => {
  const v = id === 'lens' ? counts.lens.value?.photos : counts.drive.value?.items
  return v === undefined ? undefined : f.number(v)
}
const items = computed<NavItem[]>(() => [
  { label: t('shell.home'), icon: 'i-lucide-house', to: '/', exact: true, section: 'Cloudy' },
  ...(['lens', 'drive'] as const)
    .filter((id) => session.value?.apps[id])
    .map((id, i) => ({
      label: t(`apps.${id}.name`),
      icon: id === 'lens' ? 'i-lucide-image' : 'i-lucide-hard-drive',
      to: '/' + id,
      badge: badge(id),
      ...(i === 0 ? { section: t('shell.sections.apps') } : {}),
    })),
  // Storage is the whole account's (Lens, Drive and their trashes), so it lives in Cloudy's space.
  { label: t('storage.title'), icon: 'i-lucide-cloud', to: '/storage', section: t('shell.sections.manage') },
  // Settings > Applications (D-189): administrators change it, members read it.
  { label: t('appsSettings.title'), icon: 'i-lucide-layout-grid', to: '/applications' },
])
</script>

<template>
  <AppFrame :title="$t('brand.name')" :items="items" :back="props.back" :selecting="props.selecting">
    <template v-if="$slots.toolbar" #toolbar><slot name="toolbar" /></template>
    <template v-if="$slots.selection" #selection><slot name="selection" /></template>
    <slot />
  </AppFrame>
</template>
