<script setup lang="ts">
import type { LensSearchFilters } from '~/utils/types'

// The global search field in the header of every Lens page (as in Immich): focusing it opens the search
// panel under it (a full-screen sheet on phones); Enter or Search opens the results with the filters in
// the address; Escape or a click outside closes the panel and leaves the page as it was. On the results
// page the field and the panel show the search on screen. "/" or Ctrl/⌘ K focuses the field.
const route = useRoute()
const lens = useLens()
const { t } = useI18n()
const root = ref<HTMLElement>()
const input = ref<{ inputRef?: HTMLInputElement } | null>(null)
const open = ref(false)
// Shared with the search page's phone field (the top bar's search is not shown on phones).
const sheet = useState('lens-search-sheet', () => false)
const draft = ref<LensSearchFilters>({})
const onResults = computed(() => route.path === '/lens/search')
const panelId = useId()
// The panel opens under the field and is never taller than the screen below it: the filters scroll inside,
// Clear all and Search stay visible.
const field = ref<HTMLElement>()
const space = useSpaceBelow(field, open)

function fromRoute() {
  draft.value = onResults.value ? readSearchQuery(route.query) : {}
}
watch(() => route.fullPath, () => {
  fromRoute()
  open.value = false
  sheet.value = false
}, { immediate: true })

const text = computed({
  get: () => draft.value.q ?? '',
  set: (v: string) => (draft.value = { ...draft.value, q: v || undefined }),
})
const count = computed(() => activeFilterCount(draft.value))
const placeholder = computed(() => t(`lens.search.placeholders.${draft.value.mode ?? 'context'}`))

let warmed = false
function onFocus() {
  open.value = true
  if (!warmed && (draft.value.mode ?? 'context') === 'context') {
    warmed = true
    lens.warmSearch()
  }
}
function submit() {
  const query = Object.fromEntries(Object.entries(draft.value).filter(([, v]) => v)) as Record<string, string>
  open.value = false
  sheet.value = false
  input.value?.inputRef?.blur()
  navigateTo({ path: '/lens/search', query })
}
function clear() {
  draft.value = {}
}
function close() {
  open.value = false
}
function onKeydown(e: KeyboardEvent) {
  if (e.key === 'Enter') {
    e.preventDefault()
    submit()
  } else if (e.key === 'Escape') {
    e.preventDefault()
    close()
    input.value?.inputRef?.blur()
  }
}
// Outside clicks close the panel (the draft stays until the page changes).
function onDocument(e: PointerEvent) {
  if (open.value && root.value && !root.value.contains(e.target as Node) && !(e.target as HTMLElement)?.closest('[data-reka-popper-content-wrapper], [role=listbox], [role=dialog]')) close()
}
function onShortcut(e: KeyboardEvent) {
  const target = e.target as HTMLElement
  if (target?.closest('input, textarea, select, [contenteditable], [role=dialog]')) return
  if (e.key === '/' || ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 'k')) {
    e.preventDefault()
    if (window.matchMedia('(min-width: 768px)').matches) input.value?.inputRef?.focus()
    else sheet.value = true
  }
}
onMounted(() => {
  document.addEventListener('pointerdown', onDocument, true)
  window.addEventListener('keydown', onShortcut)
})
onBeforeUnmount(() => {
  document.removeEventListener('pointerdown', onDocument, true)
  window.removeEventListener('keydown', onShortcut)
})
</script>

<template>
  <div ref="root" class="relative min-w-0 flex-1 md:max-w-2xl">
    <!-- Desktop and tablet: the field, and the panel under it -->
    <div ref="field" class="hidden md:block">
      <UInput
        ref="input"
        v-model="text"
        icon="i-lucide-search"
        size="xl"
        class="w-full"
        :ui="{ base: open ? 'rounded-[14px] rounded-b-none bg-(--ui-bg) ring-(--ui-primary)' : 'rounded-[14px] bg-(--ui-bg)' }"
        :placeholder="placeholder"
        role="combobox"
        :aria-label="$t('lens.nav.search')"
        :aria-expanded="open"
        aria-haspopup="dialog"
        :aria-controls="panelId"
        autocomplete="off"
        @focus="onFocus"
        @keydown="onKeydown"
      >
        <template #trailing>
          <UBadge v-if="count" color="primary" variant="soft" size="sm" class="me-1">{{ $t('lens.search.filtersCount', { count }) }}</UBadge>
          <UButton v-if="text || count" icon="i-lucide-x" size="xs" color="neutral" variant="link" :aria-label="$t('lens.search.clearAll')" @click="clear" />
          <UButton :icon="open ? 'i-lucide-chevron-up' : 'i-lucide-sliders-horizontal'" size="xs" color="neutral" variant="link" :aria-label="$t('lens.search.filters')" :aria-expanded="open" @click="open ? close() : onFocus()" />
        </template>
      </UInput>
      <Transition enter-active-class="transition duration-150 ease-out" enter-from-class="opacity-0 -translate-y-1" leave-active-class="transition duration-100 ease-in" leave-to-class="opacity-0 -translate-y-1">
        <div
          v-if="open"
          :id="panelId"
          role="dialog"
          :aria-label="$t('lens.search.filters')"
          class="absolute inset-x-0 top-full z-50 flex max-h-[42rem] flex-col overflow-hidden rounded-b-xl border border-t-0 border-(--ui-primary)/40 bg-(--ui-bg) shadow-2xl"
          :style="space === null ? undefined : { maxHeight: `min(42rem, ${space}px)` }"
          @keydown.esc.stop="close"
        >
          <LensSearchPanel v-model="draft" @submit="submit" @clear="clear" />
        </div>
      </Transition>
    </div>
    <!-- Phones: a button opens a full-screen sheet -->
    <UButton class="md:hidden" icon="i-lucide-search" color="neutral" variant="ghost" :aria-label="$t('lens.nav.search')" @click="sheet = true" />
    <UModal v-model:open="sheet" fullscreen :title="$t('lens.nav.search')" :ui="{ body: 'p-0 sm:p-0 flex min-h-0 flex-col overflow-hidden' }">
      <template #body>
        <div class="shrink-0 border-b border-(--ui-border) p-3">
          <UInput v-model="text" icon="i-lucide-search" size="lg" class="w-full" :placeholder="placeholder" :aria-label="$t('lens.nav.search')" autofocus @keydown="onKeydown" />
        </div>
        <LensSearchPanel v-model="draft" @submit="submit" @clear="clear" />
      </template>
    </UModal>
  </div>
</template>
