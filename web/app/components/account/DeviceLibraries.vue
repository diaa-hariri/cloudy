<script setup lang="ts">
// Photo libraries of the account's devices (D-175): backup status and albums synced from each iPhone, with the
// owner's choices. Nothing here deletes a photo: unlinking or forgetting keeps every album and item.
interface DeviceLibrary {
  id: string
  label: string
  platform: string
  last_seen_at: string | null
  device: { label: string; active: boolean } | null
  backup: { completed_at: string | null; backed_up: number; pending: number; failed: number }
  albums: { known: number; synced: number }
  sync_at: string | null
}
interface DeviceAlbum {
  id: string
  title: string
  folder: string | null
  state: 'active' | 'gone'
  selected: boolean
  never: boolean
  device_count: number
  in_cloudy: number
  album: { id: string; title: string | null } | null
  renamed_on_device: string | null
  excluded_items: number
  applying: boolean
}

const { t } = useI18n()
const api = useApi()
const toast = useToast()
const errorText = useErrorText()
const f = useFormat()

const libraries = ref<DeviceLibrary[] | null>(null)
const albums = ref<Record<string, DeviceAlbum[] | 'loading'>>({})
const open = ref<string | null>(null)
const busy = ref<string | null>(null)
const forgetting = ref<DeviceLibrary | null>(null)
const error = ref('')

async function load() {
  try {
    libraries.value = (await api.get<{ libraries: DeviceLibrary[] }>('/lens/device-libraries')).libraries
  } catch (e) {
    error.value = errorText(e)
  }
}
onMounted(load)

async function loadAlbums(id: string) {
  albums.value[id] = 'loading'
  try {
    albums.value[id] = (await api.get<{ albums: DeviceAlbum[] }>(`/lens/device-libraries/${id}/albums`)).albums
  } catch (e) {
    delete albums.value[id]
    toast.add({ title: errorText(e), color: 'error', icon: 'i-lucide-circle-alert' })
  }
}

function toggle(id: string) {
  open.value = open.value === id ? null : id
  if (open.value && !albums.value[id]) loadAlbums(id)
}

// Only the albums the person sees in Cloudy, or that need a decision; the others are the phone's own business.
function shown(list: DeviceAlbum[]) {
  return list.filter((a) => a.album || a.state === 'gone')
}

function status(a: DeviceAlbum): { label: string; color: 'success' | 'neutral' | 'warning' | 'info' } {
  if (a.state === 'gone') return { label: t('account.libraries.gone'), color: 'warning' }
  if (a.applying) return { label: t('account.libraries.applying'), color: 'info' }
  if (a.album && a.selected) return { label: t('account.libraries.synced'), color: 'success' }
  return { label: t('account.libraries.notSynced'), color: 'neutral' }
}

async function act(library: string, a: DeviceAlbum, action: 'unlink' | 'add_back' | 'use_device_title' | 'forget_gone') {
  busy.value = a.id
  try {
    await api.post(`/lens/device-libraries/${library}/albums/${a.id}/action`, { action })
    toast.add({ title: t(`account.libraries.done.${action}`), color: 'success', icon: 'i-lucide-circle-check' })
    await Promise.all([loadAlbums(library), load()])
  } catch (e) {
    toast.add({ title: errorText(e), color: 'error', icon: 'i-lucide-circle-alert' })
  } finally {
    busy.value = null
  }
}

function actions(library: string, a: DeviceAlbum) {
  const items = []
  if (a.renamed_on_device) items.push({ label: t('account.libraries.useDeviceTitle', { title: a.renamed_on_device }), icon: 'i-lucide-text-cursor-input', onSelect: () => act(library, a, 'use_device_title') })
  if (a.excluded_items) items.push({ label: t('account.libraries.addBack', a.excluded_items), icon: 'i-lucide-undo-2', onSelect: () => act(library, a, 'add_back') })
  if (a.album && a.state === 'active') items.push({ label: t('account.libraries.unlink'), icon: 'i-lucide-unlink', onSelect: () => act(library, a, 'unlink') })
  if (a.state === 'gone') items.push({ label: t('account.libraries.forgetGone'), icon: 'i-lucide-eraser', onSelect: () => act(library, a, 'forget_gone') })
  return items
}

async function forget() {
  const lib = forgetting.value
  if (!lib) return
  busy.value = lib.id
  try {
    await api.del(`/lens/device-libraries/${lib.id}`)
    toast.add({ title: t('account.libraries.forgotten', { name: lib.label }), color: 'success', icon: 'i-lucide-circle-check' })
    forgetting.value = null
    delete albums.value[lib.id]
    await load()
  } catch (e) {
    toast.add({ title: errorText(e), color: 'error', icon: 'i-lucide-circle-alert' })
  } finally {
    busy.value = null
  }
}
</script>

<template>
  <AccountSection :title="$t('account.libraries.title')" :description="$t('account.libraries.help')" wide>
    <UAlert v-if="error" color="error" variant="subtle" :title="error" />
    <USkeleton v-else-if="!libraries" class="h-20 w-full" />
    <p v-else-if="!libraries.length" class="text-sm text-(--ui-text-muted)">{{ $t('account.libraries.none') }}</p>
    <ul v-else class="space-y-3">
      <li v-for="lib in libraries" :key="lib.id" class="rounded-lg border border-(--ui-border)">
        <div class="flex flex-wrap items-center justify-between gap-3 p-3">
          <div class="flex min-w-0 items-center gap-3">
            <div class="flex size-10 shrink-0 items-center justify-center rounded-lg bg-(--ui-bg-muted)">
              <UIcon name="i-lucide-smartphone" class="size-5 text-(--ui-text-muted)" />
            </div>
            <div class="min-w-0">
              <p class="truncate text-sm font-medium text-(--ui-text-highlighted)">
                <bdi>{{ lib.label || $t('account.libraries.unnamed') }}</bdi>
                <UBadge v-if="lib.device && !lib.device.active" :label="$t('account.libraries.signedOut')" color="neutral" variant="subtle" size="sm" class="ms-2" />
              </p>
              <p class="text-xs text-(--ui-text-muted)">
                {{ lib.backup.completed_at ? $t('account.libraries.lastBackup', { when: f.brief(lib.backup.completed_at) }) : $t('account.libraries.noBackup') }}
                · {{ $t('account.libraries.backedUp', lib.backup.backed_up) }}
                <template v-if="lib.backup.pending"> · {{ $t('account.libraries.pending', lib.backup.pending) }}</template>
              </p>
              <p v-if="lib.backup.failed" class="text-xs text-(--ui-warning)">{{ $t('account.libraries.failed', lib.backup.failed) }}</p>
              <p class="text-xs text-(--ui-text-muted)">
                {{ lib.albums.synced ? $t('account.libraries.albumsSynced', lib.albums.synced) : $t('account.libraries.noAlbums') }}
                <template v-if="lib.sync_at"> · {{ $t('account.libraries.lastSync', { when: f.brief(lib.sync_at) }) }}</template>
              </p>
            </div>
          </div>
          <div class="flex gap-2">
            <UButton
              v-if="lib.albums.known"
              color="neutral"
              variant="outline"
              size="sm"
              :trailing-icon="open === lib.id ? 'i-lucide-chevron-up' : 'i-lucide-chevron-down'"
              :aria-expanded="open === lib.id"
              :aria-controls="`library-${lib.id}`"
              @click="toggle(lib.id)"
            >
              {{ $t('account.libraries.albums') }}
            </UButton>
            <UButton color="error" variant="soft" size="sm" icon="i-lucide-trash-2" :loading="busy === lib.id" @click="forgetting = lib">
              {{ $t('account.libraries.forget') }}
            </UButton>
          </div>
        </div>
        <div v-if="open === lib.id" :id="`library-${lib.id}`" class="border-t border-(--ui-border) p-3">
          <USkeleton v-if="albums[lib.id] === 'loading' || !albums[lib.id]" class="h-10 w-full" />
          <template v-else>
            <p v-if="!shown(albums[lib.id] as DeviceAlbum[]).length" class="text-sm text-(--ui-text-muted)">{{ $t('account.libraries.noAlbumsHere') }}</p>
            <ul v-else class="divide-y divide-(--ui-border)">
              <li v-for="a in shown(albums[lib.id] as DeviceAlbum[])" :key="a.id" class="flex items-center justify-between gap-3 py-2">
                <div class="min-w-0">
                  <p class="flex items-center gap-2 text-sm">
                    <NuxtLink v-if="a.album" :to="`/lens/albums/${a.album.id}`" class="truncate font-medium text-(--ui-text-highlighted) hover:underline"><bdi>{{ a.album.title }}</bdi></NuxtLink>
                    <bdi v-else class="truncate font-medium text-(--ui-text-highlighted)">{{ a.title }}</bdi>
                    <UBadge :label="status(a).label" :color="status(a).color" variant="subtle" size="sm" class="shrink-0" />
                  </p>
                  <p class="truncate text-xs text-(--ui-text-muted)">
                    {{ $t('account.libraries.inCloudy', { count: a.in_cloudy, total: a.device_count }) }}
                    <template v-if="a.excluded_items"> · {{ $t('account.libraries.removedInCloudy', a.excluded_items) }}</template>
                    <template v-if="a.renamed_on_device"> · {{ $t('account.libraries.renamed', { title: a.renamed_on_device }) }}</template>
                  </p>
                </div>
                <UDropdownMenu v-if="actions(lib.id, a).length" :items="actions(lib.id, a)" :content="{ align: 'end' }" :modal="false">
                  <UButton icon="i-lucide-ellipsis" color="neutral" variant="ghost" size="sm" :loading="busy === a.id" :aria-label="$t('account.libraries.options', { title: a.album?.title ?? a.title })" />
                </UDropdownMenu>
              </li>
            </ul>
          </template>
        </div>
      </li>
    </ul>
    <UModal
      :open="!!forgetting"
      :title="$t('account.libraries.forgetTitle', { name: forgetting?.label || $t('account.libraries.unnamed') })"
      :description="$t('account.libraries.forgetBody')"
      @update:open="(v: boolean) => { if (!v) forgetting = null }"
    >
      <template #footer>
        <div class="flex w-full justify-end gap-2">
          <UButton color="neutral" variant="ghost" @click="forgetting = null">{{ $t('common.cancel') }}</UButton>
          <UButton color="error" icon="i-lucide-trash-2" :loading="busy === forgetting?.id" @click="forget">{{ $t('account.libraries.forget') }}</UButton>
        </div>
      </template>
    </UModal>
  </AccountSection>
</template>
