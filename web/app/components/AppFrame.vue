<script setup lang="ts">
import type { NavItem } from '~/utils/types'

// The application shell (design "Clarté"): a 280 px sidebar for the current space (Home, Lens, Drive,
// Administration), a 76 px glass top bar with the space's search, the connection and sync status and the
// notification bell, then the page. Pages put their title and own controls in #toolbar (the page header at the
// top of the content) and their content in the default slot. `focus`: detail pages give the whole width to photos;
// the navigation stays in the drawer. Below 1024 px the sidebar is a drawer and phones get a tab bar.
// Pages following the design put their actions in the top bar (#actions) and, while items are selected,
// replace the top bar with their selection bar (`selecting` + #selection, design 11 and 54).
// Phones (design 05-web-mobile): the top bar shows the space's wordmark (it opens the menu), the bell and the
// account; the page's main action is a floating button (#fab) and the space's `tabs` sit at the bottom.
const props = defineProps<{
  title: string
  icon?: string
  items: NavItem[]
  tabs?: NavItem[]
  footer?: boolean
  focus?: boolean
  selecting?: boolean
  back?: { to: string; label: string }
}>()
const route = useRoute()
const space = useSpace()
const drawer = ref(false)
const brand = computed(() => (space.value === 'lens' || space.value === 'drive' ? space.value : 'cloudy'))
const hasTabs = computed(() => !props.focus && !!props.tabs?.length)
watch(() => route.fullPath, () => (drawer.value = false))
</script>

<template>
  <div class="min-h-dvh [--cloudy-topbar:76px]" :class="focus ? '' : 'lg:ps-[280px]'">
    <aside
      v-if="!focus"
      class="fixed inset-y-0 start-0 z-40 hidden w-[280px] border-e border-(--ui-border) bg-(--ui-bg) lg:block"
      :aria-label="props.title"
    >
      <ShellSidebar :space="space" :title="props.title" :items="items"><slot name="sidebar" /></ShellSidebar>
    </aside>
    <USlideover
      v-model:open="drawer"
      side="left"
      :title="props.title"
      :class="focus ? '' : 'lg:hidden'"
      :ui="{ content: 'max-w-[300px]', header: 'sr-only', body: 'p-0 sm:p-0' }"
    >
      <template #body>
        <ShellSidebar :space="space" :title="props.title" :items="items"><slot name="sidebar" /></ShellSidebar>
      </template>
    </USlideover>

    <div class="flex min-h-dvh min-w-0 flex-col sm:pb-0 [--page-gutter:calc(var(--spacing)*4)] sm:[--page-gutter:calc(var(--spacing)*6)] xl:[--page-gutter:calc(var(--spacing)*9)]">
      <header
        v-if="selecting && $slots.selection"
        class="sticky top-0 z-30 flex h-(--cloudy-topbar) items-center gap-2 bg-(--ui-bg) px-(--page-gutter) shadow-[0_8px_24px_var(--cloudy-shadow)] sm:gap-3"
      >
        <slot name="selection" />
      </header>
      <header v-else class="sticky top-0 z-30 flex h-(--cloudy-topbar) items-center gap-2 border-b border-(--ui-border) bg-(--cloudy-glass) px-(--page-gutter) backdrop-blur-xl sm:gap-3">
        <UButton
          :class="focus ? '' : 'hidden sm:inline-flex lg:hidden'"
          icon="i-lucide-menu"
          color="neutral"
          variant="ghost"
          size="lg"
          :aria-label="$t('shell.openMenu')"
          @click="drawer = true"
        />
        <button
          v-if="!focus"
          type="button"
          class="-ms-1 flex h-11 shrink-0 items-center gap-1 rounded-control px-1 sm:hidden"
          :aria-label="$t('shell.openMenu')"
          @click="drawer = true"
        >
          <img :src="`/brand/word-${brand}.svg`" alt="" width="98" height="35" class="h-8 w-auto dark:hidden">
          <img :src="`/brand/word-${brand}-dark.svg`" alt="" width="98" height="35" class="hidden h-8 w-auto dark:block">
          <UIcon name="i-lucide-chevron-down" class="size-4 text-(--ui-text-muted)" />
        </button>
        <!-- Settings (design 70) lead back home instead of searching. -->
        <NuxtLink v-if="back" :to="back.to" class="hidden h-11 items-center sm:flex gap-1.5 rounded-control px-2 text-[15px] font-medium text-(--ui-text-highlighted) hover:bg-(--ui-bg-elevated)">
          <UIcon name="i-lucide-chevron-left" class="size-5 rtl:rotate-180" />{{ back.label }}
        </NuxtLink>
        <ShellSearch v-else :space="space" class="min-w-0 flex-1 max-sm:hidden md:max-w-[560px]" />
        <div class="ms-auto flex shrink-0 items-center gap-1.5 sm:gap-2">
          <div class="hidden items-center gap-1.5 sm:flex sm:gap-2"><slot name="actions" /></div>
          <ShellSyncStatus />
          <ShellNotifications />
          <ShellAccountMenu compact class="sm:hidden" />
        </div>
      </header>
      <!-- The inline padding is a variable (--page-gutter) so full-width content (a timeline with its scrubber)
           can reach the frame's edge exactly. -->
      <main id="main" class="fadein min-w-0 flex-1 px-(--page-gutter) pt-6 sm:py-8" :class="hasTabs ? 'pb-[calc(96px+env(safe-area-inset-bottom))]' : 'pb-24'">
        <!-- The page header (designs 10, 14, 40): its title, a short line under it and its own controls. -->
        <div
          v-if="$slots.toolbar"
          class="mb-6 flex flex-wrap items-center gap-x-3 gap-y-2 [&_h1]:font-title [&_h1]:text-[28px] [&_h1]:font-semibold [&_h1]:leading-tight [&_h1]:tracking-[-0.025em] [&_h1]:text-(--ui-text-highlighted) sm:[&_h1]:text-[34px] [&_h1+p]:mt-1 [&_h1+p]:text-[14.5px] [&_h1+p]:text-(--ui-text-dimmed)"
        >
          <slot name="toolbar" />
        </div>
        <slot />
      </main>
    </div>
    <div v-if="$slots.fab && !selecting" class="fixed end-4 z-40 sm:hidden" :class="hasTabs ? 'bottom-[calc(76px+env(safe-area-inset-bottom))]' : 'bottom-[calc(1rem+env(safe-area-inset-bottom))]'">
      <slot name="fab" />
    </div>
    <ShellTabBar v-if="hasTabs" :items="tabs!" />
  </div>
</template>
