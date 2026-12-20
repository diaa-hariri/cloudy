<script setup lang="ts">
import type { LensAsset, LensLargeFiles } from '~/utils/types'

// The library's largest photos and videos, largest first (a Live Photo counts with its motion part), to
// see what takes the space. Opening one shows the viewer, where it can be archived, downloaded or trashed.
definePageMeta({ layout: 'app' })
const { t } = useI18n()
useHead({ title: () => `${t('lens.utilities.large')} · ${t('apps.lens.name')}` })
const lens = useLens()
const f = useFormat()
const kind = ref<'all' | 'photo' | 'video'>('all')
const page = ref<LensLargeFiles | null>(null)
const items = ref<LensLargeFiles['items']>([])
const failed = ref(false)
const loadingMore = ref(false)
const viewing = ref<LensAsset | null>(null)
type LargeItem = LensLargeFiles['items'][number]

async function load(reset = true) {
  try {
    const answer = await lens.largeFiles(kind.value === 'all' ? null : kind.value, reset ? 0 : items.value.length)
    items.value = reset ? answer.items : [...items.value, ...answer.items]
    page.value = answer
    failed.value = false
  } catch {
    failed.value = true
  }
}
async function loadMore() {
  loadingMore.value = true
  await load(false)
  loadingMore.value = false
}
onMounted(() => load())
watch(kind, () => {
  page.value = null
  load()
})
watch(lens.revision, () => load())
const shown = computed(() => items.value.reduce((n, a) => n + a.total_size, 0))
</script>

<template>
  <LensGate>
    <LensFrame>
      <template #toolbar>
        <UButton icon="i-lucide-arrow-left" color="neutral" variant="ghost" class="rtl:rotate-180" to="/lens/utilities" :aria-label="$t('lens.utilities.title')" />
        <div class="me-auto min-w-0">
          <h1 class="truncate">{{ $t('lens.utilities.large') }}</h1>
          <p v-if="page" class="truncate text-xs text-(--ui-text-muted)">{{ $t('lens.utilities.librarySize', { count: page.count, size: f.bytes(page.bytes) }) }}</p>
        </div>
        <LensDensityControl />
        <USelect
          v-model="kind"
          size="sm"
          class="w-36"
          :aria-label="$t('lens.utilities.kindLabel')"
          :items="[
            { value: 'all', label: t('lens.utilities.kindAll') },
            { value: 'photo', label: t('lens.utilities.kindPhotos') },
            { value: 'video', label: t('lens.utilities.kindVideos') },
          ]"
        />
      </template>
      <p class="mb-4 max-w-3xl text-sm text-(--ui-text-muted)">{{ $t('lens.utilities.largeIntro') }}</p>
      <div v-if="failed && !page" class="py-24 text-center">
        <p class="text-sm text-(--ui-text-muted)">{{ $t('common.unavailable') }}</p>
        <UButton class="mt-4" color="neutral" variant="outline" icon="i-lucide-rotate-ccw" @click="load()">{{ $t('common.retry') }}</UButton>
      </div>
      <div v-else-if="!page" class="flex justify-center py-24" role="status"><UIcon name="i-lucide-loader-circle" class="size-6 animate-spin text-(--ui-text-muted)" /><span class="sr-only">{{ $t('common.loading') }}</span></div>
      <div v-else-if="!items.length" class="grid place-items-center py-20 text-center">
        <span class="grid size-16 place-items-center rounded-2xl bg-(--ui-bg-elevated)"><UIcon name="i-lucide-hard-drive" class="size-7 text-(--ui-text-muted)" /></span>
        <p class="mt-4 font-medium text-(--ui-text-highlighted)">{{ $t('lens.utilities.largeNone') }}</p>
      </div>
      <template v-else>
        <LensJustifiedGrid :items="items" :selectable="false" :label="$t('lens.utilities.large')" :item-label="(a) => `${a.filename}, ${f.bytes((a as LargeItem).total_size)}`" @open="(a: LensAsset) => (viewing = a)">
          <template #default="{ asset }">
            <span class="pointer-events-none absolute start-1.5 bottom-1.5 rounded bg-black/60 px-1.5 py-0.5 text-xs font-semibold tabular-nums text-white">{{ f.bytes((asset as LargeItem).total_size) }}</span>
          </template>
        </LensJustifiedGrid>
        <div class="mt-6 flex flex-col items-center gap-2 text-xs text-(--ui-text-muted)">
          <span>{{ $t('lens.utilities.largeShown', { count: items.length, size: f.bytes(shown) }) }}</span>
          <UButton v-if="page.more" color="neutral" variant="outline" :loading="loadingMore" @click="loadMore">{{ $t('lens.utilities.showMore') }}</UButton>
        </div>
      </template>
      <LensViewer v-if="viewing" :asset="viewing" :list="items" view="timeline" @close="viewing = null" @navigate="(a: LensAsset) => (viewing = a)" @changed="lens.changed()" />
    </LensFrame>
  </LensGate>
</template>
