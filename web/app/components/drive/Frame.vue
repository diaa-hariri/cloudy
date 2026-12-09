<script setup lang="ts">
import type { NavItem } from '~/utils/types'

// Drive's frame: navigation (design 40-drive-mon-drive), the upload panel and the name-conflict question.
// The storage card is the shell's (Drive's share of the account); it opens Cloudy's Storage page.
const props = defineProps<{ selecting?: boolean }>()
const { t } = useI18n()
const drive = useDrive()
const f = useFormat()
const { refresh } = useStorageUsage()
const counts = useAppCounts()
const n = (v: number | undefined) => (v ? f.number(v) : undefined)
const items = computed<NavItem[]>(() => [
  { label: t('drive.nav.mine'), icon: 'i-lucide-hard-drive', to: '/drive', exact: true, also: ['/drive/folders/'], section: t('shell.sections.files') },
  { label: t('drive.nav.recent'), icon: 'i-lucide-clock', to: '/drive/recent' },
  { label: t('drive.nav.favorites'), icon: 'i-lucide-star', to: '/drive/favorites', badge: n(counts.drive.value?.favorites) },
  { label: t('drive.nav.shared'), icon: 'i-lucide-users', to: '/drive/shared' },
  { label: t('drive.nav.trash'), icon: 'i-lucide-trash-2', to: '/drive/trash', badge: n(counts.drive.value?.trash), section: t('shell.sections.manage') },
])
// Phone tabs (design 07-drive-fichiers).
const tabs = computed<NavItem[]>(() => [
  { label: t('drive.nav.files'), icon: 'i-lucide-hard-drive', to: '/drive', exact: true, also: ['/drive/folders/'] },
  { label: t('drive.nav.recent'), icon: 'i-lucide-clock', to: '/drive/recent' },
  { label: t('drive.nav.favorites'), icon: 'i-lucide-star', to: '/drive/favorites' },
  { label: t('drive.nav.shared'), icon: 'i-lucide-users', to: '/drive/shared' },
])
function loadUsage() {
  refresh()
  counts.refresh('drive')
}
onMounted(loadUsage)
watch(drive.revision, loadUsage)
</script>

<template>
  <AppFrame :title="$t('apps.drive.name')" icon="i-lucide-folder" :items="items" :tabs="tabs" :selecting="props.selecting">
    <template v-if="$slots.toolbar" #toolbar><slot name="toolbar" /></template>
    <template v-if="$slots.actions" #actions><slot name="actions" /></template>
    <template v-if="$slots.selection" #selection><slot name="selection" /></template>
    <template v-if="$slots.fab" #fab><slot name="fab" /></template>
    <slot />
    <DriveUploadPanel />
    <DriveConflictDialog />
  </AppFrame>
</template>
