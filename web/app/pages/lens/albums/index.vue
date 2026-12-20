<script setup lang="ts">
import type { LensAlbum } from '~/utils/types'

definePageMeta({ layout: 'app' })
const { t, locale } = useI18n()
useHead({ title: () => `${t('lens.nav.albums')} · ${t('apps.lens.name')}` })
const lens = useLens()
const toast = useToast()
const errorText = useErrorText()
const albums = ref<LensAlbum[] | null>(null)
const creating = ref(false)
const title = ref('')
const failed = ref(false)

async function load() {
  try {
    albums.value = (await lens.albums()).albums
    failed.value = false
  } catch {
    failed.value = true
  }
}
onMounted(load)
watch(lens.revision, load)

async function create() {
  try {
    const album = await lens.createAlbum(title.value.trim())
    creating.value = false
    title.value = ''
    await navigateTo(`/lens/albums/${album.id}`)
  } catch (e) {
    toast.add({ title: errorText(e), color: 'error' })
  }
}
// Design 14: "6 éléments · août – déc. 2026" (months, the year once when both ends share it).
const months = computed(() => new Intl.DateTimeFormat(locale.value, { month: 'short', year: 'numeric' }))
const day = (v: string) => new Date(v.includes('T') ? v : v.replace(' ', 'T'))
function span(a: LensAlbum) {
  if (!a.earliest || !a.latest) return ''
  return months.value.formatRange(day(a.earliest), day(a.latest))
}
// Tous / Mes albums / Partagés avec moi
const show = ref<'all' | 'mine' | 'shared'>('all')
const shown = computed(() => (albums.value ?? []).filter((a) => show.value === 'all' || (show.value === 'mine') === !a.owner_name))
// "Synced from Alex's iPhone", or "No longer on iPhone" once the album is gone from every device.
function syncedLabel(a: LensAlbum) {
  const live = (a.synced_from ?? []).filter((d) => d.state === 'active')
  if (!live.length) return t('lens.albums.noLongerOnDevice')
  return t('lens.albums.syncedFrom', { name: live[0]!.label || t('account.libraries.unnamed') })
}

function sharedLabel(a: LensAlbum) {
  const names = a.shared_names ?? []
  if (!names.length) return t('lens.shared.sharedWith', { count: a.shared_with })
  const more = a.shared_with - names.length
  return t('lens.albums.sharedWithNames', { names: more > 0 ? `${names.join(', ')} +${more}` : names.join(', ') })
}
const hasShared = computed(() => (albums.value ?? []).some((a) => a.owner_name))

// Pinned albums (D-196): the account's own order, the same on the web and the iPhone. Shown first, and still in
// the grid; saved at once, put back as it was when saving fails.
const pinned = computed(() => (albums.value ?? []).filter((a) => a.pinned != null).sort((a, b) => a.pinned! - b.pinned!))
const pinBusy = ref(false)
async function savePins(ids: string[]) {
  const before = new Map((albums.value ?? []).map((a) => [a.id, a.pinned ?? null]))
  for (const a of albums.value ?? []) a.pinned = ids.includes(a.id) ? ids.indexOf(a.id) : null
  pinBusy.value = true
  try {
    await lens.pinAlbums(ids)
  } catch (e) {
    for (const a of albums.value ?? []) a.pinned = before.get(a.id) ?? null
    toast.add({ title: t('lens.albums.pinFailed'), description: errorText(e), color: 'error' })
  } finally {
    pinBusy.value = false
  }
}
function togglePin(a: LensAlbum) {
  const ids = pinned.value.map((p) => p.id)
  savePins(a.pinned != null ? ids.filter((id) => id !== a.id) : [...ids, a.id])
}
function movePin(index: number, step: number) {
  const ids = pinned.value.map((p) => p.id)
  const to = index + step
  if (to < 0 || to >= ids.length) return
  ;[ids[index], ids[to]] = [ids[to]!, ids[index]!]
  savePins(ids)
}
function sourceLabel(a: LensAlbum) {
  const live = (a.synced_from ?? []).filter((d) => d.state === 'active')
  if (a.smart && live.length) return t('lens.albums.smartFrom', { name: live.map((d) => d.label || t('account.libraries.unnamed')).join(', ') })
  return syncedLabel(a)
}
</script>

<template>
  <LensGate>
    <LensFrame>
      <template #actions>
        <UButton icon="i-lucide-plus" size="lg" class="rounded-control px-4 shadow-[0_6px_16px_var(--cloudy-shadow)]" @click="creating = true"><span class="hidden sm:inline">{{ $t('lens.albums.new') }}</span><span class="sr-only sm:hidden">{{ $t('lens.albums.new') }}</span></UButton>
      </template>
      <template #toolbar>
        <div class="min-w-0 basis-full">
          <h1>{{ $t('lens.nav.albums') }}</h1>
          <p v-if="albums">{{ $t('lens.albums.count', albums.length) }}</p>
        </div>
        <div v-if="albums && hasShared" class="flex flex-wrap gap-2" role="group" :aria-label="$t('lens.albums.filter')">
          <button
            v-for="k in (['all', 'mine', 'shared'] as const)"
            :key="k"
            type="button"
            class="h-9 rounded-full border px-4 text-sm font-semibold transition-colors"
            :class="show === k ? 'border-transparent bg-(--ui-primary) text-(--ui-text-inverted)' : 'border-(--ui-border) bg-(--ui-bg) text-(--ui-text-highlighted) hover:bg-(--ui-bg-elevated)'"
            :aria-pressed="show === k"
            @click="show = k"
          >
            {{ $t(`lens.albums.show.${k}`) }}
          </button>
        </div>
      </template>
      <div v-if="failed && !albums" class="py-24 text-center text-sm text-(--ui-text-muted)">{{ $t('common.unavailable') }}</div>
      <div v-else-if="!albums" class="flex justify-center py-24" role="status"><UIcon name="i-lucide-loader-circle" class="size-6 animate-spin text-(--ui-text-muted)" /></div>
      <div v-else-if="!albums.length" class="grid place-items-center py-24 text-center">
        <span class="grid size-16 place-items-center rounded-2xl bg-(--ui-bg-elevated)"><UIcon name="i-lucide-book-image" class="size-7 text-(--ui-text-muted)" /></span>
        <p class="mt-4 font-medium text-(--ui-text-highlighted)">{{ $t('lens.albums.emptyTitle') }}</p>
        <p class="mt-1 max-w-sm text-sm text-(--ui-text-muted)">{{ $t('lens.albums.emptyHint') }}</p>
        <UButton class="mt-5" icon="i-lucide-plus" @click="creating = true">{{ $t('lens.albums.new') }}</UButton>
      </div>
      <template v-else>
        <section v-if="pinned.length" class="mb-8" :aria-label="$t('lens.albums.pinned')">
          <h2 class="mb-3 flex items-center gap-2 text-sm font-semibold text-(--ui-text-highlighted)"><UIcon name="i-lucide-pin" class="size-4 text-(--cloudy-icon)" />{{ $t('lens.albums.pinned') }}</h2>
          <ul class="grid grid-cols-2 gap-x-4 gap-y-6 sm:grid-cols-[repeat(auto-fill,minmax(14rem,1fr))] lg:gap-x-5">
            <li v-for="(album, i) in pinned" :key="`pin-${album.id}`" class="relative">
              <NuxtLink :to="`/lens/albums/${album.id}`" class="group block rounded-2xl outline-none focus-visible:ring-2 focus-visible:ring-(--ui-primary) focus-visible:ring-offset-4 focus-visible:ring-offset-(--ui-bg)">
                <span class="relative block aspect-[4/3] overflow-hidden rounded-2xl bg-(--ui-bg-elevated) shadow-[0_10px_24px_var(--cloudy-shadow)]">
                  <img v-if="album.cover?.thumb" :src="album.cover.thumb" alt="" loading="lazy" class="size-full object-cover transition-transform duration-300 group-hover:scale-[1.03]">
                  <span v-else class="grid size-full place-items-center"><UIcon :name="album.smart ? 'i-lucide-sparkles' : 'i-lucide-book-image'" class="size-8 text-(--ui-text-dimmed)" /></span>
                </span>
                <span class="mt-3 block truncate text-[15px] font-semibold text-(--ui-text-highlighted)">{{ album.title }}</span>
                <span class="mt-0.5 block truncate text-[13px] text-(--ui-text-dimmed)">{{ $t('lens.itemsCount', album.count) }}</span>
              </NuxtLink>
              <div class="mt-1.5 flex gap-1">
                <UButton size="xs" color="neutral" variant="ghost" icon="i-lucide-arrow-left" class="rtl:rotate-180" :disabled="i === 0 || pinBusy" :aria-label="$t('lens.albums.pinnedEarlier', { title: album.title })" @click="movePin(i, -1)" />
                <UButton size="xs" color="neutral" variant="ghost" icon="i-lucide-arrow-right" class="rtl:rotate-180" :disabled="i === pinned.length - 1 || pinBusy" :aria-label="$t('lens.albums.pinnedLater', { title: album.title })" @click="movePin(i, 1)" />
                <UButton size="xs" color="neutral" variant="ghost" icon="i-lucide-pin-off" :disabled="pinBusy" :aria-label="$t('lens.albums.unpin', { title: album.title })" @click="togglePin(album)" />
              </div>
            </li>
          </ul>
        </section>
        <ul class="grid grid-cols-2 gap-x-4 gap-y-6 sm:grid-cols-[repeat(auto-fill,minmax(14rem,1fr))] lg:gap-x-5">
          <li v-for="album in shown" :key="album.id" class="relative">
            <NuxtLink :to="`/lens/albums/${album.id}`" class="group block rounded-2xl outline-none focus-visible:ring-2 focus-visible:ring-(--ui-primary) focus-visible:ring-offset-4 focus-visible:ring-offset-(--ui-bg)">
              <span class="relative block aspect-[4/3] overflow-hidden rounded-2xl bg-(--ui-bg-elevated) shadow-[0_10px_24px_var(--cloudy-shadow)]">
                <img v-if="album.cover?.thumb" :src="album.cover.thumb" alt="" loading="lazy" class="size-full object-cover transition-transform duration-300 group-hover:scale-[1.03]">
                <span v-else class="grid size-full place-items-center"><UIcon :name="album.smart ? 'i-lucide-sparkles' : 'i-lucide-book-image'" class="size-8 text-(--ui-text-dimmed)" /></span>
                <span v-if="album.owner_name || album.shared_with" class="absolute start-2.5 top-2.5 flex max-w-[calc(100%-4rem)] items-center gap-1.5 rounded-full bg-black/65 px-2.5 py-1 text-xs font-semibold text-white backdrop-blur">
                  <UIcon name="i-lucide-users" class="size-3.5 shrink-0" />
                  <span class="truncate">{{ album.owner_name ? $t('lens.albums.from', { name: album.owner_name }) : sharedLabel(album) }}</span>
                </span>
                <span v-if="album.synced_from?.length" class="absolute end-2.5 bottom-2.5 flex max-w-[calc(100%-1.25rem)] items-center gap-1.5 rounded-full bg-black/65 px-2.5 py-1 text-xs font-semibold text-white backdrop-blur">
                  <UIcon :name="album.smart ? 'i-lucide-sparkles' : 'i-lucide-smartphone'" class="size-3.5 shrink-0" />
                  <span class="truncate"><bdi>{{ sourceLabel(album) }}</bdi></span>
                </span>
              </span>
              <span class="mt-3 block truncate text-[15px] font-semibold text-(--ui-text-highlighted)">{{ album.title }}</span>
              <span class="mt-0.5 block truncate text-[13px] text-(--ui-text-dimmed)">{{ $t('lens.itemsCount', album.count) }}<template v-if="span(album)"> · {{ span(album) }}</template></span>
            </NuxtLink>
            <!-- Outside the link: a control is never inside another. -->
            <UButton
              size="sm"
              color="neutral"
              variant="solid"
              :icon="album.pinned != null ? 'i-lucide-pin-off' : 'i-lucide-pin'"
              class="absolute end-2.5 top-2.5 rounded-full bg-black/65 text-white backdrop-blur hover:bg-black/75"
              :aria-label="$t(album.pinned != null ? 'lens.albums.unpin' : 'lens.albums.pin', { title: album.title })"
              :aria-pressed="album.pinned != null"
              :disabled="pinBusy"
              @click="togglePin(album)"
            />
          </li>
        </ul>
      </template>
      <UModal v-model:open="creating" :title="$t('lens.albums.new')">
        <template #body>
          <form id="new-album" @submit.prevent="create">
            <UFormField :label="$t('lens.albums.name')">
              <UInput v-model="title" autofocus maxlength="120" class="w-full" />
            </UFormField>
          </form>
        </template>
        <template #footer>
          <div class="flex w-full justify-end gap-2">
            <UButton color="neutral" variant="ghost" @click="creating = false">{{ $t('common.cancel') }}</UButton>
            <UButton type="submit" form="new-album" :disabled="!title.trim()">{{ $t('lens.albums.create') }}</UButton>
          </div>
        </template>
      </UModal>
    </LensFrame>
  </LensGate>
</template>
