<script setup lang="ts">
import type { LensAsset, LensExplore } from '~/utils/types'

// Explore (as in Immich): people, places and what was added recently, one row each, as many as the width
// allows; "View all" opens the whole collection. Media first: no statistics or descriptions.
definePageMeta({ layout: 'app' })
const { t } = useI18n()
useHead({ title: () => `${t('lens.nav.explore')} · ${t('apps.lens.name')}` })
const lens = useLens()
const data = ref<LensExplore | null>(null)
const failed = ref(false)
const viewing = ref<LensAsset | null>(null)
async function load() {
  try {
    data.value = await lens.explore()
    failed.value = false
  } catch {
    failed.value = true
  }
}
onMounted(load)
watch(lens.revision, load)

const peopleRow = ref<HTMLElement>()
const placesRow = ref<HTMLElement>()
const recentRow = ref<HTMLElement>()
const wide = useMediaQuery('(min-width: 768px)')
const peopleFit = useFitCount(peopleRow, () => (wide.value ? 112 : 84), () => (wide.value ? 20 : 12))
const placesFit = useFitCount(placesRow, () => (wide.value ? 176 : 128), () => 8)
const recentFit = useFitCount(recentRow, () => (wide.value ? 176 : 112), () => 4)
const recent = computed(() => data.value?.recent.slice(0, recentFit.value) ?? [])
const empty = computed(() => data.value && !data.value.people.length && !data.value.places.length && !data.value.recent.length)
</script>

<template>
  <LensGate>
    <LensFrame>
      <template #toolbar>
        <h1 class="me-auto">{{ $t('lens.nav.explore') }}</h1>
      </template>
      <div v-if="failed && !data" class="py-24 text-center">
        <p class="text-sm text-(--ui-text-muted)">{{ $t('common.unavailable') }}</p>
        <UButton class="mt-4" color="neutral" variant="outline" icon="i-lucide-rotate-ccw" @click="load">{{ $t('common.retry') }}</UButton>
      </div>
      <div v-else-if="empty" class="grid place-items-center py-24 text-center">
        <span class="grid size-16 place-items-center rounded-2xl bg-(--ui-bg-elevated)"><UIcon name="i-lucide-compass" class="size-7 text-(--ui-text-muted)" /></span>
        <p class="mt-4 font-medium text-(--ui-text-highlighted)">{{ $t('lens.explore.empty') }}</p>
      </div>
      <div v-else class="space-y-9">
        <!-- People -->
        <section v-if="!data || data.people.length" aria-labelledby="explore-people">
          <div class="mb-3 flex items-center gap-2">
            <h2 id="explore-people" class="me-auto text-base font-medium text-(--ui-text-highlighted)">{{ $t('lens.nav.people') }}</h2>
            <UButton to="/lens/people" size="sm" color="neutral" variant="ghost" trailing-icon="i-lucide-chevron-right" :ui="{ trailingIcon: 'rtl:rotate-180' }">{{ $t('lens.explore.viewAll') }}</UButton>
          </div>
          <ul ref="peopleRow" class="flex gap-3 md:gap-5">
            <template v-if="data">
              <li v-for="p in data.people.slice(0, peopleFit)" :key="p.id" class="w-[84px] shrink-0 md:w-28">
                <NuxtLink :to="`/lens/people/${p.id}`" class="group block text-center outline-none">
                  <span class="block aspect-square overflow-hidden rounded-full bg-(--ui-bg-elevated) ring-offset-2 ring-offset-(--ui-bg) transition-[transform,box-shadow] duration-200 group-hover:scale-[1.04] group-focus-visible:ring-2 group-focus-visible:ring-(--ui-primary)">
                    <img v-if="p.thumb" :src="p.thumb" alt="" loading="lazy" decoding="async" class="size-full object-cover">
                    <UIcon v-else name="i-lucide-user-round" class="m-auto mt-[30%] size-8 text-(--ui-text-dimmed)" />
                  </span>
                  <span class="mt-2 block truncate text-sm font-medium text-(--ui-text-highlighted)" :title="p.name">{{ p.name }}</span>
                </NuxtLink>
              </li>
            </template>
            <li v-for="n in (data ? 0 : 6)" v-else :key="n" class="w-[84px] shrink-0 md:w-28"><USkeleton class="aspect-square rounded-full" /><USkeleton class="mx-auto mt-2 h-4 w-16" /></li>
          </ul>
        </section>

        <!-- Places -->
        <section v-if="!data || data.places.length" aria-labelledby="explore-places">
          <div class="mb-3 flex items-center gap-2">
            <h2 id="explore-places" class="me-auto text-base font-medium text-(--ui-text-highlighted)">{{ $t('lens.explore.places') }}</h2>
            <UButton to="/lens/explore/places" size="sm" color="neutral" variant="ghost" trailing-icon="i-lucide-chevron-right" :ui="{ trailingIcon: 'rtl:rotate-180' }">{{ $t('lens.explore.viewAll') }}</UButton>
          </div>
          <ul ref="placesRow" class="flex gap-2">
            <template v-if="data">
              <li v-for="p in data.places.slice(0, placesFit)" :key="p.key" class="w-32 shrink-0 md:w-44"><LensPlaceCard :place="p" /></li>
            </template>
            <li v-for="n in (data ? 0 : 6)" v-else :key="n" class="w-32 shrink-0 md:w-44"><USkeleton class="aspect-square rounded-xl" /></li>
          </ul>
        </section>

        <!-- Recently added -->
        <section v-if="!data || data.recent.length" aria-labelledby="explore-recent">
          <div class="mb-3 flex items-center gap-2">
            <h2 id="explore-recent" class="me-auto text-base font-medium text-(--ui-text-highlighted)">{{ $t('lens.explore.recent') }}</h2>
            <UButton to="/lens/explore/recent" size="sm" color="neutral" variant="ghost" trailing-icon="i-lucide-chevron-right" :ui="{ trailingIcon: 'rtl:rotate-180' }">{{ $t('lens.explore.viewAll') }}</UButton>
          </div>
          <ul ref="recentRow" class="flex gap-1">
            <template v-if="data">
              <li v-for="a in recent" :key="a.id" class="w-28 shrink-0 md:w-44">
                <button type="button" class="block aspect-square w-full overflow-hidden rounded-lg outline-none ring-offset-2 ring-offset-(--ui-bg) focus-visible:ring-2 focus-visible:ring-(--ui-primary)" :aria-label="`${a.kind === 'video' ? $t('lens.video') : $t('lens.photo')}, ${a.filename}`" @click="viewing = a">
                  <LensThumb :asset="a" rounded="" />
                </button>
              </li>
            </template>
            <li v-for="n in (data ? 0 : 6)" v-else :key="n" class="w-28 shrink-0 md:w-44"><USkeleton class="aspect-square rounded-lg" /></li>
          </ul>
        </section>
      </div>
      <LensViewer v-if="viewing" :asset="viewing" :list="recent" view="timeline" @close="viewing = null" @navigate="(a: LensAsset) => (viewing = a)" @changed="lens.changed()" />
    </LensFrame>
  </LensGate>
</template>
