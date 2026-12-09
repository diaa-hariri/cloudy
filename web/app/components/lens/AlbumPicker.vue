<script setup lang="ts">
import type { LensAlbum } from '~/utils/types'

// Adds assets to an existing album or to a new one.
const props = defineProps<{ ids: string[] }>()
const emit = defineEmits<{ close: []; done: [] }>()
const lens = useLens()
const toast = useToast()
const errorText = useErrorText()
const { t } = useI18n()
const albums = ref<LensAlbum[] | null>(null)
const title = ref('')
const busy = ref(false)
onMounted(async () => {
  albums.value = (await lens.albums().catch(() => ({ albums: [] }))).albums
})

async function add(album: LensAlbum) {
  busy.value = true
  try {
    const { added } = await lens.addToAlbum(album.id, props.ids)
    toast.add({ title: t('lens.done.added', { count: added, album: album.title }), color: 'success' })
    lens.changed()
    emit('done')
  } catch (e) {
    toast.add({ title: errorText(e, { album_full: t('lens.albums.full') }), color: 'error' })
  } finally {
    busy.value = false
  }
}
async function create() {
  if (!title.value.trim()) return
  busy.value = true
  try {
    const album = await lens.createAlbum(title.value.trim(), props.ids)
    toast.add({ title: t('lens.done.added', { count: album.count, album: album.title }), color: 'success' })
    lens.changed()
    emit('done')
  } catch (e) {
    toast.add({ title: errorText(e), color: 'error' })
  } finally {
    busy.value = false
  }
}
</script>

<template>
  <UModal :open="true" :title="$t('lens.albums.addTitle', { count: ids.length })" @update:open="(v: boolean) => !v && emit('close')">
    <template #body>
      <form class="flex gap-2" @submit.prevent="create">
        <UInput v-model="title" :placeholder="$t('lens.albums.newPlaceholder')" :aria-label="$t('lens.albums.newPlaceholder')" maxlength="120" class="flex-1" />
        <UButton type="submit" icon="i-lucide-plus" :loading="busy" :disabled="!title.trim()">{{ $t('lens.albums.create') }}</UButton>
      </form>
      <div v-if="albums === null" class="flex justify-center py-8"><UIcon name="i-lucide-loader-circle" class="size-5 animate-spin text-(--ui-text-muted)" /></div>
      <ul v-else-if="albums.length" class="mt-4 max-h-80 space-y-1 overflow-y-auto">
        <li v-for="album in albums" :key="album.id">
          <button type="button" class="flex w-full items-center gap-3 rounded-lg p-2 text-start hover:bg-(--ui-bg-elevated) focus-visible:outline-2 focus-visible:outline-(--ui-primary) disabled:opacity-50" :disabled="busy" @click="add(album)">
            <span class="grid size-12 shrink-0 place-items-center overflow-hidden rounded-md bg-(--ui-bg-elevated)">
              <img v-if="album.cover?.thumb" :src="album.cover.thumb" alt="" class="size-full object-cover">
              <UIcon v-else name="i-lucide-book-image" class="size-5 text-(--ui-text-dimmed)" />
            </span>
            <span class="min-w-0">
              <span class="block truncate text-sm font-medium">{{ album.title }}</span>
              <span class="text-xs text-(--ui-text-muted)">{{ $t('lens.albums.items', { count: album.count }) }}</span>
            </span>
          </button>
        </li>
      </ul>
      <p v-else class="mt-4 text-sm text-(--ui-text-muted)">{{ $t('lens.albums.none') }}</p>
    </template>
  </UModal>
</template>
