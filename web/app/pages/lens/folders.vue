<script setup lang="ts">
import type { LensFolder } from '~/utils/types'

// Folders (owner's amendment of 2026-12-12): the library by year, month and day of capture, the order in
// which files are kept on the server. The place is in the address (?y=2024&m=03&d=05), so the browser's
// back button, links and reloads work; a day is the Library itself (grid, selection, viewer, actions).
// The same items as Photos: nothing from the locked folder, the archive or the trash.
definePageMeta({ layout: 'app' })
const { t, locale } = useI18n()
const lens = useLens()
const route = useRoute()

const part = (k: string, re: RegExp) => (typeof route.query[k] === 'string' && re.test(route.query[k] as string) ? (route.query[k] as string) : '')
const year = computed(() => part('y', /^\d{4}$/))
const month = computed(() => (year.value ? part('m', /^(0[1-9]|1[0-2])$/) : ''))
const day = computed(() => (month.value ? part('d', /^(0[1-9]|[12]\d|3[01])$/) : ''))
const parent = computed(() => [year.value, month.value].filter(Boolean).join('-'))
const dayKey = computed(() => (day.value ? `${parent.value}-${day.value}` : ''))

const order = useState<'desc' | 'asc'>('lens-folders-order', () => 'desc')
const folders = ref<LensFolder[] | null>(null)
const failed = ref(false)
let asked = 0
async function load() {
  if (dayKey.value) return
  const mine = ++asked
  failed.value = false
  try {
    const answer = await lens.folders(parent.value, order.value)
    if (mine === asked) folders.value = answer.folders
  } catch {
    if (mine === asked) failed.value = true
  }
}
watch([parent, dayKey, order], () => {
  folders.value = null
  load()
}, { immediate: true })
watch(lens.revision, load)

const at = (v: string) => new Date(`${v}T12:00:00`)
const fmt = (opts: Intl.DateTimeFormatOptions, v: string) => new Intl.DateTimeFormat(locale.value, opts).format(at(v))
const monthName = (key: string) => fmt({ month: 'long' }, `${key}-01`)
const label = (key: string) => (key.length === 4 ? key : key.length === 7 ? monthName(key) : fmt({ weekday: 'short', day: 'numeric', month: 'long' }, key))
const dayTitle = computed(() => (dayKey.value ? fmt({ weekday: 'long', day: 'numeric', month: 'long', year: 'numeric' }, dayKey.value) : ''))
const title = computed(() => (month.value ? fmt({ month: 'long', year: 'numeric' }, `${parent.value}-01`) : year.value || t('lens.nav.folders')))
useHead({ title: () => `${dayTitle.value || title.value} · ${t('apps.lens.name')}` })

const linkTo = (key: string) => {
  const [y, m, d] = key.split('-')
  return { path: '/lens/folders', query: { y, ...(m ? { m } : {}), ...(d ? { d } : {}) } }
}
// The path back up: All years › 2024 › March › Tuesday 5 March.
const crumbs = computed(() => {
  const out: { label: string; to: ReturnType<typeof linkTo> | { path: string } }[] = [{ label: t('lens.folders.all'), to: { path: '/lens/folders' } }]
  if (year.value) out.push({ label: year.value, to: linkTo(year.value) })
  if (month.value) out.push({ label: monthName(parent.value), to: linkTo(parent.value) })
  if (day.value) out.push({ label: label(dayKey.value), to: linkTo(dayKey.value) })
  return out
})
</script>

<template>
  <LensGate>
    <LensLibrary v-if="dayKey" :key="dayKey" view="day" :album-id="dayKey" :title="dayTitle">
      <template #header>
        <nav class="mb-5" :aria-label="$t('lens.folders.path')">
          <ol class="flex flex-wrap items-center gap-1 text-sm text-(--ui-text-toned)">
            <li v-for="(c, i) in crumbs" :key="i" class="flex items-center gap-1">
              <UIcon v-if="i" name="i-lucide-chevron-right" class="size-4 shrink-0 text-(--ui-text-dimmed) rtl:rotate-180" />
              <NuxtLink v-if="i < crumbs.length - 1" :to="c.to" class="rounded px-1 font-medium hover:text-(--ui-text-highlighted) hover:underline focus-visible:ring-2 focus-visible:ring-(--ui-primary) focus-visible:outline-none">{{ c.label }}</NuxtLink>
              <span v-else class="px-1 font-semibold text-(--ui-text-highlighted)" aria-current="page">{{ c.label }}</span>
            </li>
          </ol>
        </nav>
      </template>
    </LensLibrary>
    <LensFrame v-else>
      <template #toolbar>
        <div class="min-w-0 flex-1">
          <nav v-if="year" class="mb-1" :aria-label="$t('lens.folders.path')">
            <ol class="flex flex-wrap items-center gap-1 text-sm text-(--ui-text-toned)">
              <li v-for="(c, i) in crumbs.slice(0, -1)" :key="i" class="flex items-center gap-1">
                <UIcon v-if="i" name="i-lucide-chevron-right" class="size-4 shrink-0 text-(--ui-text-dimmed) rtl:rotate-180" />
                <NuxtLink :to="c.to" class="rounded px-1 font-medium hover:text-(--ui-text-highlighted) hover:underline focus-visible:ring-2 focus-visible:ring-(--ui-primary) focus-visible:outline-none">{{ c.label }}</NuxtLink>
              </li>
            </ol>
          </nav>
          <h1 class="capitalize">{{ title }}</h1>
          <p v-if="folders">{{ $t('lens.folders.count', folders.length) }} · {{ $t('lens.itemsCount', folders.reduce((n, x) => n + x.count, 0)) }}</p>
        </div>
        <div class="flex items-center gap-1 rounded-full border border-(--ui-border) p-1" role="group" :aria-label="$t('lens.folders.sort')">
          <button
            v-for="o in (['desc', 'asc'] as const)"
            :key="o"
            type="button"
            class="h-8 rounded-full px-3 text-sm font-semibold transition-colors"
            :class="order === o ? 'bg-(--ui-primary) text-(--ui-text-inverted)' : 'text-(--ui-text-highlighted) hover:bg-(--ui-bg-elevated)'"
            :aria-pressed="order === o"
            @click="order = o"
          >
            {{ $t(o === 'desc' ? 'lens.folders.newest' : 'lens.folders.oldest') }}
          </button>
        </div>
      </template>
      <div v-if="failed && !folders" class="py-24 text-center text-sm text-(--ui-text-toned)">
        {{ $t('common.unavailable') }}
        <div class="mt-3"><UButton color="neutral" variant="outline" @click="load">{{ $t('common.retry') }}</UButton></div>
      </div>
      <div v-else-if="!folders" class="flex justify-center py-24" role="status" :aria-label="$t('common.loading')"><UIcon name="i-lucide-loader-circle" class="size-6 animate-spin text-(--ui-text-muted)" /></div>
      <div v-else-if="!folders.length" class="grid place-items-center py-24 text-center">
        <span class="grid size-16 place-items-center rounded-2xl bg-(--ui-bg-elevated)"><UIcon name="i-lucide-folder-tree" class="size-7 text-(--ui-text-muted)" /></span>
        <p class="mt-4 font-medium text-(--ui-text-highlighted)">{{ $t('lens.folders.emptyTitle') }}</p>
        <p class="mt-1 max-w-sm text-sm text-(--ui-text-toned)">{{ $t('lens.folders.emptyHint') }}</p>
      </div>
      <ul v-else class="grid grid-cols-2 gap-x-4 gap-y-6 sm:grid-cols-[repeat(auto-fill,minmax(12rem,1fr))] lg:gap-x-5">
        <li v-for="folder in folders" :key="folder.folder">
          <NuxtLink :to="linkTo(folder.folder)" class="group block rounded-2xl outline-none focus-visible:ring-2 focus-visible:ring-(--ui-primary) focus-visible:ring-offset-4 focus-visible:ring-offset-(--ui-bg)">
            <span class="relative block aspect-[4/3] overflow-hidden rounded-2xl bg-(--ui-bg-elevated) shadow-[0_10px_24px_var(--cloudy-shadow)]">
              <img v-if="folder.cover?.thumb" :src="folder.cover.thumb" alt="" loading="lazy" class="size-full object-cover transition-transform duration-300 group-hover:scale-[1.03]">
              <span v-else class="grid size-full place-items-center"><UIcon name="i-lucide-folder" class="size-8 text-(--ui-text-dimmed)" /></span>
              <span class="absolute start-2.5 top-2.5 grid size-8 place-items-center rounded-full bg-black/45 text-white backdrop-blur"><UIcon name="i-lucide-folder" class="size-4" /></span>
            </span>
            <span class="mt-3 block truncate text-[15px] font-semibold capitalize text-(--ui-text-highlighted)">{{ label(folder.folder) }}</span>
            <span class="mt-0.5 block truncate text-[13px] text-(--ui-text-dimmed)">{{ $t('lens.itemsCount', folder.count) }}</span>
          </NuxtLink>
        </li>
      </ul>
      <p v-if="folders?.length && !year" class="mt-8 text-xs text-(--ui-text-dimmed)">{{ $t('lens.folders.undated') }}</p>
    </LensFrame>
  </LensGate>
</template>
