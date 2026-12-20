<script setup lang="ts">
import type { LensExplore } from '~/utils/types'

// The Library (design 06-lens-bibliotheque): the phone tab that gathers what the sidebar lists on wider
// screens: favourites, archive, utilities and trash, then people, places and Explore as picture cards.
definePageMeta({ layout: 'app' })
const { t } = useI18n()
useHead({ title: () => `${t('lens.nav.library')} · ${t('apps.lens.name')}` })
const lens = useLens()
const counts = useAppCounts()
const data = ref<LensExplore | null>(null)
async function load() {
  data.value = await lens.explore().catch(() => null)
}
onMounted(() => {
  load()
  counts.refresh('lens')
})
watch(lens.revision, load)

const links = computed(() => [
  { to: '/lens/favorites', icon: 'i-lucide-heart', label: t('lens.nav.favorites'), tint: 'err' as const },
  { to: '/lens/memories', icon: 'i-lucide-calendar-heart', label: t('lens.nav.memories'), tint: 'gray' as const },
  { to: '/lens/folders', icon: 'i-lucide-folder-tree', label: t('lens.nav.folders'), tint: 'gray' as const },
  { to: '/lens/archive', icon: 'i-lucide-archive', label: t('lens.nav.archive'), tint: 'gray' as const },
  { to: '/lens/utilities', icon: 'i-lucide-toolbox', label: t('lens.nav.utilities'), tint: 'mem' as const },
  { to: '/lens/sharing', icon: 'i-lucide-users-round', label: t('lens.nav.sharing'), tint: 'mem' as const },
  { to: '/lens/locked', icon: 'i-lucide-shield', label: t('lens.nav.locked'), tint: 'gray' as const },
  { to: '/lens/trash', icon: 'i-lucide-trash-2', label: t('lens.nav.trash'), tint: 'gray' as const },
])
const people = computed(() => data.value?.people.slice(0, 4) ?? [])
const named = computed(() => data.value?.people.filter((p) => p.name).length ?? 0)
const initials = (name: string) => name.split(/\s+/).map((w) => w[0]).slice(0, 2).join('').toUpperCase()
</script>

<template>
  <LensGate>
    <LensFrame>
      <template #toolbar>
        <div class="me-auto min-w-0">
          <h1>{{ $t('lens.nav.library') }}</h1>
          <p>{{ $t('lens.library.subtitle') }}</p>
        </div>
      </template>
      <ul class="grid grid-cols-2 gap-3 lg:grid-cols-4">
        <li v-for="l in links" :key="l.to">
          <NuxtLink :to="l.to" class="flex h-14 items-center gap-3 rounded-2xl bg-(--ui-bg) px-4 text-[15px] font-semibold text-(--ui-text-highlighted) shadow-[0_6px_18px_var(--cloudy-shadow)] ring-1 ring-(--ui-border) transition-colors hover:bg-(--ui-bg-elevated)">
            <UIcon :name="l.icon" class="size-5 shrink-0" :class="l.tint === 'err' ? 'text-(--fg-err)' : 'text-(--cloudy-icon)'" />
            <span class="truncate">{{ l.label }}</span>
          </NuxtLink>
        </li>
      </ul>

      <ul class="mt-6 grid grid-cols-2 gap-x-3 gap-y-5 md:grid-cols-3 xl:grid-cols-4">
        <li>
          <NuxtLink to="/lens/people" class="group block outline-none">
            <span class="grid aspect-square grid-cols-2 gap-2 rounded-[20px] bg-(--ui-bg) p-3 shadow-[0_8px_22px_var(--cloudy-shadow)] ring-1 ring-(--ui-border) group-focus-visible:ring-2 group-focus-visible:ring-(--ui-primary)">
              <span v-for="p in people" :key="p.id" class="grid aspect-square place-items-center overflow-hidden rounded-full bg-(image:--cloudy-avatar-gradient) text-lg font-semibold text-white">
                <img v-if="p.thumb" :src="p.thumb" alt="" loading="lazy" class="size-full object-cover">
                <span v-else>{{ initials(p.name || '?') }}</span>
              </span>
              <span v-if="data && !people.length" class="col-span-2 grid place-items-center text-(--ui-text-dimmed)"><UIcon name="i-lucide-users-round" class="size-8" /></span>
            </span>
            <span class="mt-2.5 block text-[15px] font-semibold text-(--ui-text-highlighted)">{{ $t('lens.nav.people') }}</span>
            <span class="block text-[13px] text-(--ui-text-dimmed)">{{ $t('lens.people.meta', { people: $t('lens.people.total', counts.lens.value?.people ?? data?.people.length ?? 0), named: $t('lens.people.namedCount', named) }) }}</span>
          </NuxtLink>
        </li>
        <li>
          <NuxtLink to="/lens/places" class="group block outline-none">
            <span class="relative block aspect-square overflow-hidden rounded-[20px] bg-(--tint-ok) shadow-[0_8px_22px_var(--cloudy-shadow)] ring-1 ring-(--ui-border) group-focus-visible:ring-2 group-focus-visible:ring-(--ui-primary)">
              <img v-if="data?.places[0]?.tile || data?.places[0]?.thumb" :src="(data.places[0].tile || data.places[0].thumb)!" alt="" loading="lazy" class="size-full object-cover">
              <UIcon v-else name="i-lucide-map" class="absolute inset-0 m-auto size-9 text-(--fg-ok)" />
            </span>
            <span class="mt-2.5 block text-[15px] font-semibold text-(--ui-text-highlighted)">{{ $t('lens.nav.map') }}</span>
            <span class="block text-[13px] text-(--ui-text-dimmed)">{{ $t('lens.library.places', data?.places.length ?? 0) }}</span>
          </NuxtLink>
        </li>
        <li>
          <NuxtLink to="/lens/explore" class="group block outline-none">
            <span class="relative block aspect-square overflow-hidden rounded-[20px] bg-(--ui-bg-elevated) shadow-[0_8px_22px_var(--cloudy-shadow)] ring-1 ring-(--ui-border) group-focus-visible:ring-2 group-focus-visible:ring-(--ui-primary)">
              <img v-if="data?.recent[0]?.thumb" :src="data.recent[0].thumb" alt="" loading="lazy" class="size-full object-cover">
              <UIcon v-else name="i-lucide-compass" class="absolute inset-0 m-auto size-9 text-(--ui-text-dimmed)" />
            </span>
            <span class="mt-2.5 block text-[15px] font-semibold text-(--ui-text-highlighted)">{{ $t('lens.nav.explore') }}</span>
            <span class="block text-[13px] text-(--ui-text-dimmed)">{{ $t('lens.library.exploreHint') }}</span>
          </NuxtLink>
        </li>
      </ul>
    </LensFrame>
  </LensGate>
</template>
