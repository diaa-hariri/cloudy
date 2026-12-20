<script setup lang="ts">
import type { LensAlbum } from '~/utils/types'

definePageMeta({ layout: 'app' })
const route = useRoute()
const lens = useLens()
const toast = useToast()
const errorText = useErrorText()
const { t } = useI18n()
const id = computed(() => String(route.params.id))
const album = ref<LensAlbum | null>(null)
const missing = ref(false)
const renaming = ref(false)
const title = ref('')
const deleting = ref(false)
const sharing = ref(false)
const leaving = ref(false)
const { session } = useSession()
useHead({ title: () => `${album.value?.title ?? t('lens.nav.albums')} · ${t('apps.lens.name')}` })

async function load() {
  try {
    album.value = await lens.album(id.value)
  } catch {
    missing.value = true
  }
}
onMounted(load)
watch([lens.revision, id], load)

async function rename() {
  try {
    album.value = await lens.updateAlbum(id.value, { title: title.value.trim() })
    renaming.value = false
  } catch (e) {
    toast.add({ title: errorText(e), color: 'error' })
  }
}
async function leave() {
  try {
    await lens.unshare(id.value, session.value?.user.email ?? '')
    await navigateTo('/lens/albums')
  } catch (e) {
    toast.add({ title: errorText(e), color: 'error' })
  }
}
const menu = computed(() =>
  album.value?.role === 'owner'
    ? [[
        { label: t('lens.shared.share'), icon: 'i-lucide-user-plus', onSelect: () => (sharing.value = true) },
        { label: t('lens.albums.rename'), icon: 'i-lucide-pencil', onSelect: () => { title.value = album.value?.title ?? ''; renaming.value = true } },
        { label: t('lens.albums.delete'), icon: 'i-lucide-trash-2', color: 'error' as const, onSelect: () => (deleting.value = true) },
      ]]
    : [[{ label: t('lens.shared.leave'), icon: 'i-lucide-log-out', color: 'error' as const, onSelect: () => (leaving.value = true) }]],
)

async function remove() {
  try {
    await lens.deleteAlbum(id.value)
    toast.add({ title: t('lens.albums.deleted'), color: 'success' })
    await navigateTo('/lens/albums')
  } catch (e) {
    toast.add({ title: errorText(e), color: 'error' })
  }
}
</script>

<template>
  <LensGate>
    <LensFrame v-if="missing">
      <div class="grid place-items-center py-24 text-center">
        <UIcon name="i-lucide-book-x" class="size-8 text-(--ui-text-dimmed)" />
        <p class="mt-3 text-sm text-(--ui-text-muted)">{{ $t('lens.albums.notFound') }}</p>
        <UButton class="mt-4" to="/lens/albums" color="neutral" variant="outline">{{ $t('lens.nav.albums') }}</UButton>
      </div>
    </LensFrame>
    <LensLibrary v-else view="album" :album-id="id" :title="album?.title ?? ''" :role="album?.role ?? 'viewer'">
      <template #title>
        {{ album?.title ?? '' }}
        <span v-if="album?.owner_name" class="ms-2 align-middle text-xs font-normal text-(--ui-text-muted)">{{ $t('lens.shared.by', { name: album.owner_name }) }}</span>
      </template>
      <template #actions>
        <UButton v-if="album?.role === 'owner'" icon="i-lucide-user-plus" color="neutral" variant="ghost" class="hidden sm:inline-flex" @click="sharing = true">
          {{ album.shared_with ? $t('lens.shared.sharedWith', { count: album.shared_with }) : $t('lens.shared.share') }}
        </UButton>
        <UDropdownMenu v-if="album" :items="menu" :content="{ align: 'end' }">
          <UButton icon="i-lucide-ellipsis" color="neutral" variant="ghost" :aria-label="$t('lens.albums.options')" />
        </UDropdownMenu>
      </template>
    </LensLibrary>
    <LensShareDialog v-if="sharing && album" :album-id="id" :title="album.title" @close="sharing = false" @changed="load" />
    <UModal v-model:open="leaving" :title="$t('lens.shared.leaveTitle', { title: album?.title ?? '' })" :description="$t('lens.shared.leaveBody')">
      <template #footer>
        <div class="flex w-full justify-end gap-2">
          <UButton color="neutral" variant="ghost" @click="leaving = false">{{ $t('common.cancel') }}</UButton>
          <UButton color="error" icon="i-lucide-log-out" @click="leave">{{ $t('lens.shared.leave') }}</UButton>
        </div>
      </template>
    </UModal>
    <UModal v-model:open="renaming" :title="$t('lens.albums.rename')">
      <template #body>
        <form id="rename-album" @submit.prevent="rename">
          <UFormField :label="$t('lens.albums.name')"><UInput v-model="title" autofocus maxlength="120" class="w-full" /></UFormField>
        </form>
      </template>
      <template #footer>
        <div class="flex w-full justify-end gap-2">
          <UButton color="neutral" variant="ghost" @click="renaming = false">{{ $t('common.cancel') }}</UButton>
          <UButton type="submit" form="rename-album" :disabled="!title.trim()">{{ $t('common.save') }}</UButton>
        </div>
      </template>
    </UModal>
    <UModal v-model:open="deleting" :title="$t('lens.albums.deleteTitle', { title: album?.title ?? '' })" :description="$t('lens.albums.deleteBody')">
      <template #footer>
        <div class="flex w-full justify-end gap-2">
          <UButton color="neutral" variant="ghost" @click="deleting = false">{{ $t('common.cancel') }}</UButton>
          <UButton color="error" icon="i-lucide-trash-2" @click="remove">{{ $t('lens.albums.delete') }}</UButton>
        </div>
      </template>
    </UModal>
  </LensGate>
</template>
