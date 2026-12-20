<script setup lang="ts">
import type { LensAsset, LensMemory } from '~/utils/types'
import { intlLocale } from '~~/i18n/plurals'

// Memories (the iPhone's Library › Memories): photos and videos taken on this day in earlier years, one
// section per year, newest year first; the viewer moves within the year.
definePageMeta({ layout: 'app' })
const { t, locale } = useI18n()
useHead({ title: () => `${t('lens.nav.memories')} · ${t('apps.lens.name')}` })
const lens = useLens()
const memories = ref<LensMemory[] | null>(null)
const failed = ref(false)
const viewing = ref<{ asset: LensAsset; list: LensAsset[] } | null>(null)
const today = computed(() => new Intl.DateTimeFormat(intlLocale(locale.value), { day: 'numeric', month: 'long' }).format(new Date()))
async function load() {
  try {
    memories.value = (await lens.memories()).memories
    failed.value = false
  } catch {
    failed.value = true
  }
}
onMounted(load)
watch(lens.revision, load)
</script>

<template>
  <LensGate>
    <LensFrame>
      <template #toolbar>
        <div class="me-auto min-w-0">
          <h1 class="truncate">{{ $t('lens.nav.memories') }}</h1>
          <p class="truncate">{{ $t('lens.memories.of', { date: today }) }}</p>
        </div>
        <LensDensityControl v-if="memories?.length" />
      </template>
      <div v-if="failed && !memories" class="py-24 text-center">
        <p class="text-sm text-(--ui-text-muted)">{{ $t('common.unavailable') }}</p>
        <UButton class="mt-4" color="neutral" variant="outline" icon="i-lucide-rotate-ccw" @click="load">{{ $t('common.retry') }}</UButton>
      </div>
      <div v-else-if="!memories" class="flex justify-center py-24" role="status"><UIcon name="i-lucide-loader-circle" class="size-6 animate-spin text-(--ui-text-muted)" /></div>
      <div v-else-if="!memories.length" class="mx-auto max-w-sm py-24 text-center">
        <UIcon name="i-lucide-calendar-heart" class="size-10 text-(--ui-text-dimmed)" />
        <h2 class="mt-3 font-title text-lg font-semibold text-(--ui-text-highlighted)">{{ $t('lens.memories.emptyTitle') }}</h2>
        <p class="mt-1 text-sm text-(--ui-text-muted)">{{ $t('lens.memories.emptyText') }}</p>
      </div>
      <div v-else class="space-y-10">
        <section v-for="m in memories" :key="m.year" :aria-labelledby="`memories-${m.year}`">
          <h2 :id="`memories-${m.year}`" class="mb-3 flex flex-wrap items-baseline gap-x-2.5">
            <span class="font-title text-[19px] font-semibold tracking-[-0.02em] text-(--ui-text-highlighted)">{{ $t('lens.memories.yearsAgo', m.years_ago) }}</span>
            <span class="text-sm text-(--ui-text-dimmed)" dir="ltr">{{ m.year }}</span>
            <span class="text-sm text-(--ui-text-dimmed)">· {{ $t('lens.itemsCount', m.items.length) }}</span>
          </h2>
          <LensJustifiedGrid :items="m.items" :selectable="false" :label="$t('lens.memories.yearsAgo', m.years_ago)" @open="(a: LensAsset) => (viewing = { asset: a, list: m.items })" />
        </section>
      </div>
      <LensViewer
        v-if="viewing"
        :asset="viewing.asset"
        :list="viewing.list"
        view="timeline"
        @close="viewing = null"
        @navigate="(a: LensAsset) => viewing && (viewing = { asset: a, list: viewing.list })"
        @changed="lens.changed()"
      />
    </LensFrame>
  </LensGate>
</template>
