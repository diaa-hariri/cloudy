<script setup lang="ts">
import type { Space } from '~/utils/types'

// The top bar's search for the current space: Lens has its full search (filters panel, "/" and ⌘K);
// Drive searches names and opens /drive/search; Flow filters its tasks (in memory: addresses are logged); Home and Administration open the command palette, which
// searches photos and files and jumps to any page.
defineProps<{ space: Space }>()
const route = useRoute()
const { t } = useI18n()
const { palette } = useShellDialogs()
const driveQuery = ref(route.path === '/drive/search' ? String(route.query.q || '') : '')
const driveInput = ref<{ inputRef?: HTMLInputElement } | null>(null)
watch(() => route.fullPath, () => {
  if (route.path === '/drive/search') driveQuery.value = String(route.query.q || '')
})
const words = flowSearch
const flowInput = ref<{ inputRef?: HTMLInputElement } | null>(null)
function searchFlow() {
  if (words.value.trim() && route.query.view !== 'all') navigateTo('/flow?view=all')
}
const mac = ref(false)
onMounted(() => (mac.value = usesAppleKeys()))

function searchDrive() {
  const q = driveQuery.value.trim()
  if (q) navigateTo({ path: '/drive/search', query: { q } })
}
defineShortcuts({
  meta_k: {
    usingInput: true,
    handler: () => {
      if (route.path.startsWith('/lens')) return // Lens's own field handles it
      if (route.path.startsWith('/drive')) driveInput.value?.inputRef?.focus()
      else if (route.path === '/flow') flowInput.value?.inputRef?.focus()
      else palette.value = true
    },
  },
})
</script>

<template>
  <div class="flex min-w-0 items-center">
    <LensSearchBar v-if="space === 'lens'" class="w-full" />
    <form v-else-if="space === 'drive'" role="search" class="w-full" @submit.prevent="searchDrive">
      <UInput
        ref="driveInput"
        v-model="driveQuery"
        icon="i-lucide-search"
        size="xl"
        :placeholder="t('shell.searchDrive')"
        :aria-label="t('shell.searchDrive')"
        class="w-full"
        :ui="{ base: 'rounded-[14px] bg-(--ui-bg)' }"
      >
        <template #trailing>
          <UKbd class="hidden md:inline-flex">{{ mac ? '⌘' : 'Ctrl' }} K</UKbd>
        </template>
      </UInput>
    </form>
    <form v-else-if="space === 'flow'" role="search" class="w-full" @submit.prevent="searchFlow">
      <UInput ref="flowInput" v-model="words" icon="i-lucide-search" size="xl" :placeholder="t('flow.search')" :aria-label="t('flow.search')" class="w-full" :ui="{ base: 'rounded-[14px] bg-(--ui-bg)' }" @update:model-value="searchFlow">
        <template #trailing><UKbd class="hidden md:inline-flex">{{ mac ? '⌘' : 'Ctrl' }} K</UKbd></template>
      </UInput>
    </form>
    <button
      v-else
      type="button"
      class="flex h-11 w-full items-center gap-3 rounded-[14px] border border-(--ui-border) bg-(--ui-bg) px-3.5 text-start text-(--ui-text-dimmed) transition-colors hover:border-(--ui-border-accented)"
      @click="palette = true"
    >
      <UIcon name="i-lucide-search" class="size-5 shrink-0 text-(--cloudy-icon)" />
      <span class="flex-1 truncate">{{ t('shell.searchCloudy') }}</span>
      <UKbd class="hidden md:inline-flex">{{ mac ? '⌘' : 'Ctrl' }} K</UKbd>
    </button>
  </div>
</template>
