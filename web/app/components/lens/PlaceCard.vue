<script setup lang="ts">
import type { LensPlaceCard } from '~/utils/types'

// A place: a square cover photo from the owner's own library, the place's name over a soft shade.
// Opens the search results with this place as a filter (country, region and name together, as stored: the
// card shows them in the interface language).
const props = defineProps<{ place: LensPlaceCard; showCountry?: boolean }>()
const countryName = useCountryName()
const to = computed(() => ({
  path: '/lens/search',
  query: { country: props.place.country || '-', ...(props.place.region ? { region: props.place.original_region ?? props.place.region } : {}), city: props.place.original_name ?? props.place.name },
}))
</script>

<template>
  <NuxtLink
    :to="to"
    class="group relative block aspect-square overflow-hidden rounded-xl bg-(--ui-bg-elevated) outline-none ring-offset-2 ring-offset-(--ui-bg) focus-visible:ring-2 focus-visible:ring-(--ui-primary)"
    :aria-label="[place.name, sameRegion(place) ? '' : place.region, countryName(place.country)].filter(Boolean).join(', ')"
  >
    <img v-if="place.thumb" :src="place.thumb" alt="" loading="lazy" decoding="async" class="size-full object-cover transition-transform duration-300 group-hover:scale-[1.04]">
    <span v-else class="grid size-full place-items-center"><UIcon name="i-lucide-map-pin" class="size-7 text-(--ui-text-dimmed)" /></span>
    <span class="pointer-events-none absolute inset-x-0 bottom-0 h-2/3 bg-linear-to-t from-black/70 via-black/25 to-transparent" />
    <span class="pointer-events-none absolute inset-x-0 bottom-0 p-2.5 text-white">
      <span class="block truncate text-sm font-semibold leading-tight drop-shadow">{{ place.name }}</span>
      <span v-if="showCountry" class="block truncate text-xs text-white/80">{{ countryName(place.country) }}</span>
    </span>
  </NuxtLink>
</template>
