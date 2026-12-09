<script setup lang="ts">
import type { NavItem } from '~/utils/types'

// Phone tab bar (below 640 px, design 05-web-mobile): the space's four destinations, the current one in a dark
// pill. Everything else is in the menu behind the space's wordmark.
defineProps<{ items: NavItem[] }>()
const route = useRoute()
const active = (item: NavItem) => isActive(item, route.path)
</script>

<template>
  <nav
    class="fixed inset-x-0 bottom-0 z-40 flex border-t border-(--ui-border) bg-(--cloudy-glass) px-2 pb-[env(safe-area-inset-bottom)] backdrop-blur-xl sm:hidden"
    :aria-label="$t('shell.tabs')"
  >
    <NuxtLink
      v-for="item in items"
      :key="item.to"
      :to="item.to"
      class="flex h-[68px] min-w-0 flex-1 flex-col items-center justify-center gap-1 text-[11.5px] font-medium"
      :class="active(item) ? 'font-semibold text-(--ui-text-highlighted)' : 'text-(--ui-text-muted)'"
      :aria-current="active(item) ? 'page' : undefined"
    >
      <span class="flex h-8 w-14 items-center justify-center rounded-full transition-colors" :class="active(item) ? 'bg-(--ui-primary) text-(--ui-text-inverted)' : ''">
        <UIcon :name="item.icon" class="size-5" />
      </span>
      <span class="max-w-full truncate px-1">{{ item.short || item.label }}</span>
    </NuxtLink>
  </nav>
</template>
