<script setup lang="ts">
import type { CommandPaletteGroup, CommandPaletteItem } from '@nuxt/ui'

// Command palette (⌘/Ctrl J everywhere, ⌘/Ctrl K outside Lens and Drive): search photos or files for the
// typed words, or go to any page the account may open.
const { t } = useI18n()
const { session } = useSession()
const { palette, help } = useShellDialogs()
const term = ref('')
watch(palette, (v) => v || (term.value = ''))

function go(to: string | { path: string; query?: Record<string, string> }) {
  palette.value = false
  return navigateTo(to)
}

const groups = computed<CommandPaletteGroup<CommandPaletteItem>[]>(() => {
  const s = session.value
  const q = term.value.trim()
  const out: CommandPaletteGroup<CommandPaletteItem>[] = []
  if (q) {
    out.push({
      id: 'search',
      label: t('shell.palette.search'),
      ignoreFilter: true,
      items: [
        ...(s?.apps.lens ? [{ label: t('shell.palette.searchPhotos', { q }), icon: 'i-lucide-images', onSelect: () => go({ path: '/lens/search', query: { q } }) }] : []),
        ...(s?.apps.drive ? [{ label: t('shell.palette.searchFiles', { q }), icon: 'i-lucide-folder-search', onSelect: () => go({ path: '/drive/search', query: { q } }) }] : []),
      ],
    })
  }
  const page = (label: string, icon: string, to: string) => ({ label, icon, onSelect: () => go(to) })
  const pages = [page(t('shell.home'), 'i-lucide-house', '/')]
  if (s?.apps.lens) {
    pages.push(
      page(t('lens.nav.photos'), 'i-lucide-images', '/lens'),
      page(t('lens.nav.explore'), 'i-lucide-compass', '/lens/explore'),
      page(t('lens.nav.memories'), 'i-lucide-calendar-heart', '/lens/memories'),
      page(t('lens.nav.people'), 'i-lucide-users-round', '/lens/people'),
      page(t('lens.nav.map'), 'i-lucide-map', '/lens/places'),
      page(t('lens.nav.albums'), 'i-lucide-book-image', '/lens/albums'),
      page(t('lens.nav.folders'), 'i-lucide-folder-tree', '/lens/folders'),
      page(t('lens.nav.favorites'), 'i-lucide-heart', '/lens/favorites'),
      page(t('lens.nav.utilities'), 'i-lucide-toolbox', '/lens/utilities'),
      page(t('lens.nav.sharing'), 'i-lucide-users-round', '/lens/sharing'),
      page(t('lens.nav.locked'), 'i-lucide-shield', '/lens/locked'),
      page(`${t('lens.nav.trash')} · ${t('apps.lens.name')}`, 'i-lucide-trash-2', '/lens/trash'),
    )
  }
  if (s?.apps.drive) {
    pages.push(
      page(t('drive.nav.mine'), 'i-lucide-hard-drive', '/drive'),
      page(t('drive.nav.recent'), 'i-lucide-clock', '/drive/recent'),
      page(t('drive.nav.shared'), 'i-lucide-users', '/drive/shared'),
      page(`${t('drive.nav.trash')} · ${t('apps.drive.name')}`, 'i-lucide-trash-2', '/drive/trash'),
    )
  }
  if (s?.apps.flow) {
    pages.push(
      page(`${t('flow.nav.day')} · ${t('apps.flow.name')}`, 'i-lucide-sun', '/flow'),
      page(`${t('flow.nav.sprints')} · ${t('apps.flow.name')}`, 'i-cloudy-track', '/flow?view=sprints'),
      page(`${t('flow.nav.projects')} · ${t('apps.flow.name')}`, 'i-lucide-layout-grid', '/flow?view=projects'),
    )
  }
  pages.push(page(t('nav.account'), 'i-lucide-settings', '/account'))
  if (s?.admin) pages.push(page(t('nav.admin'), 'i-lucide-shield', '/admin'))
  out.push({ id: 'pages', label: t('shell.palette.pages'), items: pages })
  out.push({
    id: 'actions',
    label: t('shell.palette.actions'),
    items: [{ label: t('shell.help'), icon: 'i-lucide-keyboard', onSelect: () => { palette.value = false; help.value = true } }],
  })
  return out
})

defineShortcuts({ meta_j: { usingInput: true, handler: () => (palette.value = !palette.value) } })
</script>

<template>
  <UModal v-model:open="palette" :title="t('shell.palette.title')" :ui="{ content: 'sm:max-w-xl rounded-[24px]', header: 'sr-only' }">
    <template #content>
      <UCommandPalette
        v-model:search-term="term"
        :groups="groups"
        :placeholder="t('shell.palette.placeholder')"
        :close="false"
        class="h-[min(480px,70dvh)]"
      />
    </template>
  </UModal>
</template>
