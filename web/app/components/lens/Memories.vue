<script setup lang="ts">
import type { LensMemory } from '~/utils/types'
import { intlLocale } from '~~/i18n/plurals'

// "On this day" in earlier years, above the timeline (design 10): one landscape card per year, with its
// item count and the place most of them were taken; each card opens Search on those three days.
const lens = useLens()
const { t, locale } = useI18n()
const today = computed(() => new Intl.DateTimeFormat(intlLocale(locale.value), { day: 'numeric', month: 'long' }).format(new Date()))
function note(m: LensMemory) {
  const tally = new Map<string, number>()
  for (const a of m.items) if (a.place) tally.set(a.place, (tally.get(a.place) ?? 0) + 1)
  const place = [...tally].sort((a, b) => b[1] - a[1])[0]?.[0]
  const n = t('lens.itemsCount', m.items.length)
  return place ? `${n} · ${place}` : n
}
const memories = ref<LensMemory[]>([])
onMounted(async () => {
  memories.value = (await lens.memories().catch(() => ({ memories: [] }))).memories
})
function range(m: LensMemory) {
  const d = new Date()
  const iso = (offset: number) => {
    const x = new Date(Date.UTC(m.year, d.getMonth(), d.getDate() + offset))
    return x.toISOString().slice(0, 10)
  }
  return { from: iso(-1), to: iso(1) }
}
</script>

<template>
  <section v-if="memories.length" class="mb-8" :aria-label="$t('lens.memories.title')">
    <h2 class="mb-3.5 flex flex-wrap items-baseline gap-x-2.5">
      <span class="font-title text-[19px] font-semibold tracking-[-0.02em] text-(--ui-text-highlighted)">{{ $t('lens.memories.title') }}</span>
      <span class="text-sm text-(--ui-text-dimmed)">{{ $t('lens.memories.of', { date: today }) }}</span>
      <NuxtLink to="/lens/memories" class="ms-auto text-sm font-medium text-(--ui-primary) hover:underline">{{ $t('lens.memories.seeAll') }}</NuxtLink>
    </h2>
    <ul class="-mx-1 flex gap-4 overflow-x-auto px-1 pb-3">
      <li v-for="m in memories" :key="m.year" class="shrink-0">
        <NuxtLink :to="{ path: '/lens/search', query: range(m) }" class="group relative block h-44 w-32 overflow-hidden rounded-[18px] sm:h-40 sm:w-60 bg-(--ui-bg-elevated) shadow-[0_10px_24px_var(--cloudy-shadow)] outline-none focus-visible:ring-2 focus-visible:ring-(--ui-primary) focus-visible:ring-offset-2 focus-visible:ring-offset-(--ui-bg)">
          <LensThumb v-if="m.items[0]" :asset="m.items[0]" :badges="false" rounded="" class="transition-transform duration-300 group-hover:scale-[1.04]" />
          <span class="absolute inset-x-0 bottom-0 bg-linear-to-t from-black/70 via-black/25 to-transparent px-3 pt-10 pb-2.5 text-white sm:px-4 sm:pb-3">
            <span class="block font-title text-base font-semibold leading-tight tracking-[-0.03em] sm:text-xl">{{ $t('lens.memories.yearsAgo', m.years_ago) }}</span>
            <span class="mt-0.5 block truncate text-[13px] text-white/80">{{ note(m) }}</span>
          </span>
        </NuxtLink>
      </li>
    </ul>
  </section>
</template>
