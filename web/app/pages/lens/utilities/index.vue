<script setup lang="ts">
import type { LensUtilities } from '~/utils/types'
import { toneStyle } from '~/utils/files'

// Library utilities (as in Immich's Utilities page): review duplicates and similar shots, see what takes
// the most space, give locations to items without one, and follow the background analysis of the library.
definePageMeta({ layout: 'app' })
const { t } = useI18n()
useHead({ title: () => `${t('lens.utilities.title')} · ${t('apps.lens.name')}` })
const lens = useLens()
const f = useFormat()
const data = ref<LensUtilities | null>(null)
const failed = ref(false)
async function load() {
  try {
    data.value = await lens.utilities()
    failed.value = false
  } catch {
    failed.value = true
  }
}
onMounted(load)
watch(lens.revision, load)
const pending = computed(() => {
  const p = data.value?.processing
  return p ? p.media + p.faces + p.search + p.duplicates : 0
})
// Design 29: what the recommended choices for duplicates would free, then one card per utility with its count
// and a few of its items.
const reclaimable = ref<number | null>(null)
async function loadReclaimable() {
  if (!data.value?.duplicates) return (reclaimable.value = 0)
  try {
    reclaimable.value = (await lens.duplicates('duplicate')).groups.reduce((n, g) => n + g.reclaimable, 0)
  } catch {
    reclaimable.value = null
  }
}
watch(data, loadReclaimable)
const cards = computed(() => {
  const d = data.value
  return [
    { to: '/lens/utilities/duplicates', icon: 'i-lucide-copy', tone: 'info' as const, title: t('lens.utilities.duplicatesShort'), text: t('lens.utilities.duplicatesCard'), value: d && f.number(d.duplicates), samples: d?.samples.duplicate },
    { to: { path: '/lens/utilities/duplicates', query: { level: 'similar' } }, icon: 'i-lucide-layers', tone: 'mem' as const, title: t('lens.utilities.similar'), text: t('lens.utilities.similarCard'), value: d && f.number(d.similar), samples: d?.samples.similar },
    { to: '/lens/utilities/large-files', icon: 'i-lucide-hard-drive', tone: 'vio' as const, title: t('lens.utilities.largeShort'), text: t('lens.utilities.largeCard'), value: d && f.bytes(d.bytes), samples: d?.samples.large },
    { to: { path: '/lens/search', query: { location: 'without' } }, icon: 'i-lucide-map-pin-plus', tone: 'ok' as const, title: t('lens.utilities.unlocatedShort'), text: t('lens.utilities.unlocatedCard'), value: d && f.number(d.unlocated), samples: d?.samples.unlocated },
    { to: '/lens/people/unassigned', icon: 'i-lucide-scan-face', tone: 'err' as const, title: t('lens.utilities.facesShort'), text: t('lens.utilities.facesCard'), value: d && f.number(d.unassigned_faces), samples: d?.samples.faces },
  ]
})
</script>

<template>
  <LensGate>
    <LensFrame>
      <template #toolbar>
        <div class="me-auto min-w-0">
          <h1 class="truncate">{{ $t('lens.utilities.title') }}</h1>
          <p class="truncate">{{ $t('lens.utilities.subtitle') }}</p>
        </div>
      </template>
      <div v-if="failed && !data" class="py-24 text-center">
        <p class="text-sm text-(--ui-text-muted)">{{ $t('common.unavailable') }}</p>
        <UButton class="mt-4" color="neutral" variant="outline" icon="i-lucide-rotate-ccw" @click="load">{{ $t('common.retry') }}</UButton>
      </div>
      <template v-else>
        <NuxtLink
          to="/lens/utilities/duplicates"
          class="mb-6 flex items-center gap-4 rounded-[20px] bg-(image:--cloudy-reclaim-gradient) px-5 py-4 text-white shadow-[0_14px_30px_var(--cloudy-shadow)] outline-none focus-visible:ring-2 focus-visible:ring-(--ui-primary) focus-visible:ring-offset-2 focus-visible:ring-offset-(--ui-bg)"
        >
          <span class="grid size-12 shrink-0 place-items-center rounded-2xl bg-white/20"><UIcon name="i-lucide-sparkles" class="size-6" /></span>
          <span class="min-w-0 flex-1">
            <span class="block text-[13px] text-white/85">{{ $t('lens.utilities.reclaimable') }}</span>
            <span v-if="reclaimable !== null" class="block font-title text-[26px] font-semibold leading-tight tracking-[-0.02em] tabular-nums">{{ f.bytes(reclaimable) }}</span>
            <USkeleton v-else class="mt-1 h-7 w-28 bg-white/25" />
          </span>
          <span class="hidden text-end text-[13px] text-white/85 sm:block">{{ reclaimable ? $t('lens.utilities.reclaimHint') : $t('lens.utilities.nothingToFree') }}</span>
        </NuxtLink>

        <ul class="grid gap-4 sm:grid-cols-2 lg:grid-cols-3 2xl:grid-cols-4">
          <li v-for="c in cards" :key="c.title">
            <NuxtLink :to="c.to" class="group flex h-full flex-col rounded-[20px] bg-(--ui-bg) p-5 shadow-[0_8px_22px_var(--cloudy-shadow)] ring-1 ring-(--ui-border) outline-none transition-transform hover:-translate-y-0.5 focus-visible:ring-2 focus-visible:ring-(--ui-primary)">
              <span class="flex items-start justify-between gap-3">
                <span class="grid size-11 place-items-center rounded-control" :style="toneStyle(c.tone)"><UIcon :name="c.icon" class="size-5" /></span>
                <span v-if="c.value" class="font-title text-[28px] font-semibold leading-none tracking-[-0.02em] tabular-nums text-(--ui-text-highlighted)">{{ c.value }}</span>
                <USkeleton v-else class="h-7 w-10" />
              </span>
              <span class="mt-4 block text-[17px] font-semibold text-(--ui-text-highlighted)">{{ c.title }}</span>
              <span class="mt-1 block text-sm text-(--ui-text-muted)">{{ c.text }}</span>
              <span v-if="c.samples?.length" class="mt-4 flex gap-2" aria-hidden="true">
                <img v-for="(src, i) in c.samples" :key="i" :src="src" alt="" loading="lazy" class="size-12 rounded-[10px] object-cover">
              </span>
            </NuxtLink>
          </li>
        </ul>

        <section class="mt-8 rounded-[20px] bg-(--ui-bg) p-5 ring-1 ring-(--ui-border)" :aria-label="$t('lens.utilities.processing')">
          <p class="flex items-center gap-2 text-sm font-medium" role="status">
            <UIcon :name="pending ? 'i-lucide-loader-circle' : 'i-lucide-circle-check'" class="size-4" :class="pending ? 'animate-spin text-(--ui-text-muted)' : 'text-(--ui-success)'" />
            {{ !data ? $t('common.loading') : pending ? $t('lens.utilities.analysing', { count: pending }) : $t('lens.utilities.upToDate') }}
          </p>
          <dl v-if="data" class="mt-3 grid grid-cols-2 gap-3 text-sm sm:grid-cols-4">
            <div v-for="k in (['media', 'faces', 'search', 'duplicates'] as const)" :key="k" class="rounded-xl bg-(--ui-bg-elevated)/60 p-3">
              <dt class="text-xs text-(--ui-text-muted)">{{ $t(`lens.utilities.step.${k}`) }}</dt>
              <dd class="mt-0.5 font-medium tabular-nums">{{ data.processing[k] ? $t('lens.utilities.waiting', { count: data.processing[k] }) : $t('lens.utilities.done') }}</dd>
            </div>
          </dl>
        </section>
      </template>
    </LensFrame>
  </LensGate>
</template>
