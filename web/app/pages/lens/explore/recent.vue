<script setup lang="ts">
import type { LensAsset } from '~/utils/types'

// Recently added: by the date items came into Cloudy (upload or import), newest first, whatever their
// capture date; new uploads appear on their own. Pages follow a cursor, so they never shift.
definePageMeta({ layout: 'app' })
const { t } = useI18n()
useHead({ title: () => `${t('lens.explore.recent')} · ${t('apps.lens.name')}` })
const lens = useLens()
const items = ref<LensAsset[] | null>(null)
const next = ref<string | null>(null)
const failed = ref(false)
const more = ref(false)
const viewing = ref<LensAsset | null>(null)
const selected = ref(new Set<string>())
async function load() {
  try {
    const page = await lens.recent()
    items.value = page.items
    next.value = page.next
    failed.value = false
  } catch {
    failed.value = true
  }
}
async function loadMore() {
  if (!next.value || more.value) return
  more.value = true
  try {
    const page = await lens.recent(next.value)
    items.value = [...(items.value ?? []), ...page.items]
    next.value = page.next
  } finally {
    more.value = false
  }
}
onMounted(load)
watch(lens.revision, load)
function toggle(a: LensAsset) {
  const s = new Set(selected.value)
  if (s.has(a.id)) s.delete(a.id)
  else s.add(a.id)
  selected.value = s
}
function back() {
  if (window.history.state?.back) useRouter().back()
  else navigateTo('/lens/explore')
}
</script>

<template>
  <LensGate>
    <LensFrame>
      <template #toolbar>
        <UButton icon="i-lucide-arrow-left" color="neutral" variant="ghost" class="rtl:rotate-180" :aria-label="$t('common.back')" @click="back" />
        <div class="me-auto min-w-0">
          <h1 class="truncate">{{ $t('lens.explore.recent') }}</h1>
          <p class="truncate text-xs text-(--ui-text-muted)">{{ $t('lens.explore.recentHint') }}</p>
        </div>
        <LensDensityControl v-if="items?.length" />
      </template>
      <div v-if="failed && !items" class="py-24 text-center">
        <p class="text-sm text-(--ui-text-muted)">{{ $t('common.unavailable') }}</p>
        <UButton class="mt-4" color="neutral" variant="outline" icon="i-lucide-rotate-ccw" @click="load">{{ $t('common.retry') }}</UButton>
      </div>
      <div v-else-if="!items" class="flex justify-center py-24" role="status"><UIcon name="i-lucide-loader-circle" class="size-6 animate-spin text-(--ui-text-muted)" /></div>
      <div v-else-if="!items.length" class="py-24 text-center text-sm text-(--ui-text-muted)">{{ $t('lens.explore.noRecent') }}</div>
      <LensJustifiedGrid v-else :items="items" :selectable="false" :label="$t('lens.explore.recent')" @open="(a: LensAsset) => (viewing = a)" @near-end="loadMore" />
      <LensViewer v-if="viewing" :asset="viewing" :list="items ?? []" view="timeline" @close="viewing = null" @navigate="(a: LensAsset) => (viewing = a)" @changed="lens.changed()" @near-end="loadMore" />
    </LensFrame>
  </LensGate>
</template>
