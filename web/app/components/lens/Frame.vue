<script setup lang="ts">
import type { NavItem } from '~/utils/types'

// Lens's frame: navigation (design 10-lens-photos) and the upload panel (shared with Drive). The storage card
// is the shell's.
const props = defineProps<{ focus?: boolean; selecting?: boolean }>()
const { t } = useI18n()
const lens = useLens()
const f = useFormat()
const { refresh } = useStorageUsage()
const counts = useAppCounts()
onMounted(() => counts.refresh('lens'))
watch(lens.revision, () => {
  refresh()
  counts.refresh('lens')
})
// Counts as in the design: totals always, archive, trash and items to review only when there are some.
const n = (v: number | undefined, always = true) => (v === undefined || (!v && !always) ? undefined : f.number(v))
const items = computed<NavItem[]>(() => {
  const c = counts.lens.value ?? undefined
  return [
    { label: t('lens.nav.photos'), icon: 'i-lucide-images', to: '/lens', exact: true, section: t('shell.sections.library'), badge: n(c?.photos) },
    { label: t('lens.nav.explore'), icon: 'i-lucide-compass', to: '/lens/explore' },
    { label: t('lens.nav.memories'), icon: 'i-lucide-calendar-heart', to: '/lens/memories' },
    { label: t('lens.nav.people'), icon: 'i-lucide-users-round', to: '/lens/people', badge: n(c?.people) },
    { label: t('lens.nav.map'), icon: 'i-lucide-map', to: '/lens/places', badge: n(c?.located) },
    { label: t('lens.nav.albums'), icon: 'i-lucide-book-image', to: '/lens/albums', badge: n(c?.albums) },
    { label: t('lens.nav.folders'), icon: 'i-lucide-folder-tree', to: '/lens/folders' },
    { label: t('lens.nav.favorites'), icon: 'i-lucide-heart', to: '/lens/favorites', badge: n(c?.favorites) },
    { label: t('lens.nav.archive'), icon: 'i-lucide-archive', to: '/lens/archive', section: t('shell.sections.organize'), badge: n(c?.archive, false) },
    { label: t('lens.nav.utilities'), icon: 'i-lucide-toolbox', to: '/lens/utilities', badge: n(c?.to_review, false), alert: true },
    { label: t('lens.nav.sharing'), icon: 'i-lucide-users-round', to: '/lens/sharing' },
    { label: t('lens.nav.locked'), icon: 'i-lucide-shield', to: '/lens/locked' },
    { label: t('lens.nav.trash'), icon: 'i-lucide-trash-2', to: '/lens/trash', badge: n(c?.trash, false) },
  ]
})
// Phone tabs (design 05-web-mobile): the rest of Lens is gathered on the Library page.
const tabs = computed<NavItem[]>(() => [
  { label: t('lens.nav.photos'), icon: 'i-lucide-images', to: '/lens', exact: true },
  { label: t('lens.nav.search'), icon: 'i-lucide-search', to: '/lens/search' },
  { label: t('lens.nav.albums'), icon: 'i-lucide-book-image', to: '/lens/albums' },
  {
    label: t('lens.nav.library'),
    icon: 'i-lucide-layout-grid',
    to: '/lens/library',
    also: ['/lens/explore', '/lens/people', '/lens/places', '/lens/favorites', '/lens/folders', '/lens/archive', '/lens/trash', '/lens/utilities', '/lens/similar', '/lens/memories'],
  },
])
</script>

<template>
  <AppFrame :title="$t('apps.lens.name')" icon="i-lucide-aperture" :items="items" :tabs="tabs" :focus="props.focus" :selecting="props.selecting">
    <template v-if="$slots.toolbar" #toolbar><slot name="toolbar" /></template>
    <template v-if="$slots.actions" #actions><slot name="actions" /></template>
    <template v-if="$slots.selection" #selection><slot name="selection" /></template>
    <template v-if="$slots.fab" #fab><slot name="fab" /></template>
    <slot />
    <DriveUploadPanel />
  </AppFrame>
</template>
