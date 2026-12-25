<script setup lang="ts">
import type { DriveNode, Usage } from '~/utils/types'

// Cloudy › Storage (design 60-drive-stockage, moved from Drive to Cloudy's own space): what the account
// stores, the share of Lens and Drive with their trashes, the quota, the server disk and the largest Drive
// files. Every figure comes from Core's one account of stored files (`GET storage/usage`): each stored file
// counts once, Drive versions and trashed items included, so the parts add up to the total.
definePageMeta({ layout: 'app' })
const { t, locale } = useI18n()
useHead({ title: () => t('storage.title') })
const api = useApi()
const drive = useDrive()
const { session } = useSession()
const f = useFormat()
const toast = useToast()
const errorText = useErrorText()
const router = useRouter()

const usage = ref<Usage | null>(null)
const largest = ref<DriveNode[] | null>(null)
const failed = ref(false)
const shared = useStorageUsage()
const hasLens = computed(() => !!session.value?.apps.lens)
const hasDrive = computed(() => !!session.value?.apps.drive)

async function load() {
  failed.value = false
  const [u, big] = await Promise.allSettled([
    api.get<Usage>('/storage/usage'),
    hasDrive.value ? drive.largeFiles() : Promise.resolve(null),
  ])
  usage.value = u.status === 'fulfilled' ? u.value : null
  if (usage.value) shared.usage.value = usage.value // the sidebar card shows the same figures
  largest.value = big.status === 'fulfilled' && big.value ? big.value.items : []
  failed.value = !usage.value
  follow()
}
// While permanently deleted files are being removed from the disk, look again shortly: the notice goes away
// (or reports a failure) without a reload.
let timer: ReturnType<typeof setTimeout> | undefined
let polls = 0
function follow() {
  clearTimeout(timer)
  if (!usage.value?.cleanup?.releasing_files || polls >= 40) return
  polls++
  timer = setTimeout(load, usage.value.cleanup.failed_files ? 15000 : 3000)
}
onMounted(load)
onBeforeUnmount(() => clearTimeout(timer))
watch(drive.revision, () => { polls = 0; load() })
watch(useLens().revision, () => { polls = 0; load() })

// Lens and Drive, each with its trash (the trash keeps counting until it is emptied or expires).
const apps = computed(() => {
  const b = usage.value?.by_app
  if (!b || b.unavailable) return []
  const out = []
  if (hasLens.value || b.lens) out.push({ key: 'lens', name: t('apps.lens.name'), sub: t('storage.lensSub'), bytes: b.lens, trash: b.trash?.lens || 0, icon: '/brand/lens-small.svg', to: '/lens', trashTo: '/lens/trash' })
  if (hasDrive.value || b.drive) out.push({ key: 'drive', name: t('apps.drive.name'), sub: t('storage.driveSub'), bytes: b.drive, trash: b.trash?.drive || 0, icon: '/brand/drive-small.svg', to: '/drive', trashTo: '/drive/trash' })
  return out
})

const segments = computed(() => {
  const b = usage.value?.by_app
  if (!b || b.unavailable) return []
  const k = b.kinds
  const out = []
  if (hasLens.value || b.lens) {
    out.push({ key: 'photos', label: t('storage.lensPhotos'), sub: t('storage.lensPhotosSub'), bytes: k?.lens.photos || 0, color: '#FF5A3C' })
    out.push({ key: 'videos', label: t('storage.lensVideos'), sub: t('storage.lensVideosSub'), bytes: k?.lens.videos || 0, color: '#7A5CFF' })
  }
  if (hasDrive.value || b.drive) {
    out.push({ key: 'docs', label: t('storage.driveDocs'), sub: t('storage.driveDocsSub'), bytes: k?.drive.documents || 0, color: '#0E9C80' })
    out.push({ key: 'media', label: t('storage.driveMedia'), sub: t('storage.driveMediaSub'), bytes: k?.drive.media || 0, color: '#4A5CF0' })
  }
  if (b.flow) out.push({ key: 'flow', label: t('storage.flowFiles'), sub: t('storage.flowFilesSub'), bytes: b.flow, color: '#4FA63C' })
  if (hasLens.value || b.trash?.lens) out.push({ key: 'lensTrash', label: t('storage.lensTrash'), sub: t('storage.trashSub'), bytes: b.trash?.lens || 0, color: '#B49AA0' })
  if (hasDrive.value || b.trash?.drive) out.push({ key: 'driveTrash', label: t('storage.driveTrash'), sub: t('storage.trashSub'), bytes: b.trash?.drive || 0, color: '#9AA0B4' })
  // Files deleted before the current deletion policy still count until garbage collection takes them.
  const c = usage.value?.cleanup
  if (c?.bytes) out.push({ key: 'cleanup', label: t('storage.cleanup'), sub: cleanupWhen(c.freed_by), bytes: c.bytes, color: '#C9CDD9' })
  return out
})
function cleanupWhen(at: string | null) {
  const due = at ? new Date(at) : null
  if (!due || due.getTime() <= Date.now()) return t('storage.cleanupSoon')
  return t('storage.cleanupSub', { when: due.toLocaleString(locale.value, { day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' }) })
}
const segmentTotal = computed(() => segments.value.reduce((a, s) => a + s.bytes, 0))
// The account's view (summary v2): used, what it can still add and why that is the limit. Server-wide
// figures (disk capacity, other files) are for administrators, on Administration › Storage.
const account = computed(() => usage.value?.summary?.account ?? null)
const isAdmin = computed(() => !!session.value?.admin)
// The bar's full width is what the account could reach: used plus available (its quota when the quota is the
// limit). Without summary v2 (older server) it is the quota, or the account's own total.
const scale = computed(() => {
  const a = account.value
  if (a) return Math.max(1, a.used_bytes + a.reserved_bytes + a.available_bytes)
  return Math.max(1, usage.value?.quota_bytes || segmentTotal.value)
})
const limitLine = computed(() => {
  const a = account.value
  if (!a) return usage.value?.quota_bytes ? t('storage.ofQuota', { quota: f.bytes(usage.value.quota_bytes) }) : t('storage.noQuota')
  if (!a.storage_writable) return t('storage.notWritable')
  if (a.limited_by === 'quota') return t('storage.limitQuota', { quota: f.bytes(a.quota_bytes || 0) })
  return a.quota_bytes ? t('storage.limitServerQuota', { quota: f.bytes(a.quota_bytes) }) : t('storage.limitServer')
})

// --- largest files -------------------------------------------------------------------------------------
const selected = ref(new Set<string>())
const allSelected = computed(() => !!largest.value?.length && largest.value.every((n) => selected.value.has(n.id)))
function toggle(id: string) {
  const next = new Set(selected.value)
  next.has(id) ? next.delete(id) : next.add(id)
  selected.value = next
}
function toggleAll() {
  selected.value = allSelected.value ? new Set() : new Set(largest.value?.map((n) => n.id))
}
const day = (v: string) => new Date(v.replace(' ', 'T')).toLocaleDateString(locale.value, { day: 'numeric', month: 'short' })
const where = (n: DriveNode) => (n.location || []).map((c) => (c.is_root ? t('drive.nav.mine') : c.name)).join(' › ')
const locationOf = (n: DriveNode) => (n.parent_id && !n.location?.[n.location.length - 1]?.is_root ? `/drive/folders/${n.parent_id}` : '/drive')
function show(n: DriveNode) {
  router.push({ path: locationOf(n), query: { preview: n.id } })
}
async function act(fn: () => Promise<unknown>, done: string) {
  try {
    await fn()
    toast.add({ title: done, color: 'success', icon: 'i-lucide-circle-check' })
  } catch (e) {
    toast.add({ title: errorText(e), color: 'error' })
  } finally {
    selected.value = new Set()
    drive.changed()
  }
}
async function trash(list: DriveNode[]) {
  const done: DriveNode[] = []
  try {
    for (const n of list) {
      await drive.trash(n.id)
      done.push(n)
    }
  } catch (e) {
    toast.add({ title: errorText(e), color: 'error' })
  } finally {
    selected.value = new Set()
    drive.changed()
  }
  if (!done.length) return
  toast.add({
    title: t('drive.done.trashed', { count: done.length }),
    color: 'success',
    icon: 'i-lucide-circle-check',
    actions: [{ label: t('common.undo'), icon: 'i-lucide-undo-2', color: 'neutral', variant: 'outline', onClick: () => {
      void act(async () => { for (const n of done) await drive.restore(n.id) }, t('drive.done.restored', { count: done.length }))
    } }],
  })
}
async function download(n: DriveNode) {
  try {
    await downloadNode(drive, n.id)
  } catch (e) {
    toast.add({ title: errorText(e), color: 'error' })
  }
}
const menu = (n: DriveNode) => [
  [
    { label: t('drive.actions.preview'), icon: 'i-lucide-eye', onSelect: () => show(n) },
    { label: t('storage.openLocation'), icon: 'i-lucide-folder-open', onSelect: () => router.push(locationOf(n)) },
    { label: t('drive.actions.download'), icon: 'i-lucide-download', onSelect: () => download(n) },
  ],
  [{ label: t('drive.actions.trash'), icon: 'i-lucide-trash-2', color: 'error' as const, onSelect: () => trash([n]) }],
]
const selection = computed(() => (largest.value || []).filter((n) => selected.value.has(n.id)))
</script>

<template>
  <HomeFrame :selecting="selection.length > 0">
      <template #selection>
        <div class="flex min-w-0 flex-1 items-center gap-2" role="toolbar" :aria-label="$t('drive.selected', { count: selection.length })">
          <UButton icon="i-lucide-x" color="neutral" variant="ghost" size="lg" :aria-label="$t('drive.clearSelection')" @click="selected = new Set()" />
          <span class="me-auto truncate font-title text-xl font-semibold tracking-[-0.02em] text-(--ui-text-highlighted)">{{ $t('drive.selectedTitle', selection.length) }}</span>
          <UButton color="error" variant="ghost" icon="i-lucide-trash-2" @click="trash(selection)">{{ $t('drive.actions.trash') }}</UButton>
        </div>
      </template>

      <div class="flex flex-col gap-[30px] pb-14">
        <header class="flex flex-col gap-1.5">
          <h1 class="font-title text-[34px] font-semibold leading-tight tracking-[-0.025em] text-(--ui-text-highlighted)">{{ $t('storage.title') }}</h1>
          <p class="text-[14.5px] text-(--ui-text-dimmed)">{{ $t('storage.subtitle') }}</p>
        </header>

        <UAlert
          v-if="usage?.cleanup?.failed_files"
          color="warning"
          variant="subtle"
          icon="i-lucide-triangle-alert"
          :title="$t('storage.releaseFailed', { count: usage.cleanup.failed_files }, usage.cleanup.failed_files)"
        />
        <p v-else-if="usage?.cleanup?.releasing_files" class="flex items-center gap-2 text-[13.5px] text-(--ui-text-muted)" role="status">
          <UIcon name="i-lucide-loader-circle" class="size-4 shrink-0 animate-spin motion-reduce:animate-none" aria-hidden="true" />
          {{ $t('storage.releasing', { size: f.bytes(usage.cleanup.releasing_bytes || 0) }) }}
        </p>

        <UAlert v-if="failed" color="error" variant="subtle" icon="i-lucide-circle-alert" :title="$t('common.loadFailed')" :actions="[{ label: $t('common.retry'), onClick: load }]" />
        <template v-else>
          <section class="flex flex-col gap-[18px] rounded-3xl border border-(--ui-border) bg-(--ui-bg) p-6" :aria-label="$t('storage.breakdown')">
            <USkeleton v-if="!usage" class="h-16 w-72" />
            <div v-else class="flex flex-wrap items-end gap-x-10 gap-y-4">
              <div class="flex flex-col gap-1">
                <span class="text-[13px] font-medium text-(--ui-text-muted)">{{ $t('storage.usedLabel') }}</span>
                <span class="font-title text-[40px] font-semibold leading-none tracking-[-0.02em] tabular-nums text-(--ui-text-highlighted)">{{ f.bytes(usage.used_bytes) }}</span>
              </div>
              <div v-if="account" class="flex flex-col gap-1">
                <span class="text-[13px] font-medium text-(--ui-text-muted)">{{ $t('storage.availableLabel') }}</span>
                <span class="font-title text-[26px] font-semibold leading-none tabular-nums" :class="account.available_bytes === 0 ? 'text-(--ui-error)' : 'text-(--ui-text-highlighted)'">{{ f.bytes(account.available_bytes) }}</span>
              </div>
              <div v-if="usage.quota_bytes" class="flex flex-col gap-1">
                <span class="text-[13px] font-medium text-(--ui-text-muted)">{{ $t('storage.quotaLabel') }}</span>
                <span class="font-title text-[26px] font-semibold leading-none tabular-nums text-(--ui-text-highlighted)">{{ f.bytes(usage.quota_bytes) }}</span>
              </div>
              <UButton v-if="isAdmin" to="/admin/storage" class="ms-auto" color="neutral" variant="outline" icon="i-lucide-hard-drive">{{ $t('storage.serverDetails') }}</UButton>
            </div>
            <div class="flex h-[18px] overflow-hidden rounded-[9px] bg-(--ui-bg-elevated)" role="img" :aria-label="segments.map((s) => `${s.label} ${f.bytes(s.bytes)}`).join(', ') + (account ? `, ${$t('storage.availableLabel')} ${f.bytes(account.available_bytes)}` : '')">
              <span v-for="s in segments.filter((x) => x.bytes > 0)" :key="s.key" :title="s.label" :style="{ width: `${Math.max(0.4, (s.bytes / scale) * 100)}%`, background: s.color }" />
            </div>
            <p v-if="usage" class="text-[13.5px] text-(--ui-text-muted)">{{ limitLine }}</p>
            <p v-if="account?.saved_bytes" class="text-[13.5px] text-(--ui-text-muted)">
              {{ $t('storage.dedup', { logical: f.bytes(account.logical_bytes || 0), saved: f.bytes(account.saved_bytes) }) }}
            </p>
          </section>

          <div v-if="apps.length" class="grid grid-cols-[repeat(auto-fill,minmax(280px,1fr))] gap-3">
            <div v-for="a in apps" :key="a.key" class="flex items-center gap-3.5 rounded-2xl border border-(--ui-border) bg-(--ui-bg) p-4">
              <img :src="a.icon" alt="" width="40" height="40" class="size-10 shrink-0">
              <span class="flex min-w-0 flex-1 flex-col gap-px">
                <NuxtLink :to="a.to" class="w-fit rounded text-[15px] font-semibold text-(--ui-text-highlighted) hover:underline">{{ a.name }}</NuxtLink>
                <span class="text-[12.5px] text-(--ui-text-dimmed)">{{ a.sub }} · {{ a.trash ? $t('storage.inTrash', { size: f.bytes(a.trash) }) : $t('storage.noTrash') }}</span>
              </span>
              <span class="flex flex-col items-end gap-0.5">
                <span class="text-[17px] font-semibold tabular-nums text-(--ui-text-highlighted)">{{ f.bytes(a.bytes) }}</span>
                <NuxtLink :to="a.trashTo" class="rounded text-[12.5px] font-medium text-(--ui-text-muted) hover:text-(--ui-text-highlighted) hover:underline">{{ $t('storage.openTrash') }}</NuxtLink>
              </span>
            </div>
          </div>

          <div class="grid grid-cols-[repeat(auto-fill,minmax(220px,1fr))] gap-3">
            <div v-for="s in segments" :key="s.key" class="flex items-center gap-3 rounded-2xl border border-(--ui-border) bg-(--ui-bg) p-3.5">
              <span class="size-3 shrink-0 rounded-[4px]" :style="{ background: s.color }" aria-hidden="true" />
              <span class="flex min-w-0 flex-1 flex-col gap-px">
                <span class="text-[14.5px] font-semibold text-(--ui-text-highlighted)">{{ s.label }}</span>
                <span class="text-[12.5px] text-(--ui-text-dimmed)">{{ s.sub }}</span>
              </span>
              <span class="text-[15px] font-semibold tabular-nums text-(--ui-text-highlighted)">{{ f.bytes(s.bytes) }}</span>
            </div>
          </div>
          <p class="-mt-4 text-[13px] text-(--ui-text-dimmed)">{{ $t('storage.note') }} {{ $t('storage.physical') }}</p>

          <section v-if="hasDrive" class="flex flex-col gap-3" aria-labelledby="largest">
            <div class="flex items-center gap-2.5">
              <h2 id="largest" class="flex-1 text-lg font-semibold tracking-[-0.01em] text-(--ui-text-highlighted)">{{ $t('storage.largest') }}</h2>
              <UButton v-if="session?.apps.lens" to="/lens/utilities" color="neutral" variant="outline" size="lg" icon="i-lucide-sparkles">{{ $t('storage.lensUtilities') }}</UButton>
            </div>
            <div class="overflow-hidden rounded-[20px] border border-(--ui-border) bg-(--ui-bg)">
              <div v-if="!largest" class="space-y-2 p-4" role="status"><USkeleton v-for="i in 4" :key="i" class="h-12" /></div>
              <p v-else-if="!largest.length" class="py-12 text-center text-sm text-(--ui-text-muted)">{{ $t('storage.noFiles') }}</p>
              <div v-else role="grid" :aria-label="$t('storage.largest')">
                <div role="row" class="grid h-11 grid-cols-[44px_minmax(0,1fr)_96px_52px] items-center text-xs font-semibold uppercase tracking-[0.05em] text-(--ui-text-dimmed) md:grid-cols-[44px_minmax(0,1fr)_150px_150px_112px_52px]">
                  <span role="columnheader" class="flex justify-center"><UCheckbox :model-value="allSelected" :aria-label="$t('drive.selectAll')" @update:model-value="toggleAll" /></span>
                  <span role="columnheader" class="ps-3">{{ $t('drive.columns.name') }}</span>
                  <span role="columnheader" class="hidden md:block">{{ $t('drive.columns.owner') }}</span>
                  <span role="columnheader" class="hidden md:block">{{ $t('drive.columns.updated') }}</span>
                  <span role="columnheader" class="pe-4 text-end">{{ $t('drive.columns.size') }}</span>
                  <span role="columnheader"><span class="sr-only">{{ $t('drive.actions.moreLabel') }}</span></span>
                </div>
                <div
                  v-for="n in largest"
                  :key="n.id"
                  role="row"
                  :aria-selected="selected.has(n.id)"
                  class="group grid min-h-[63px] grid-cols-[44px_minmax(0,1fr)_96px_52px] items-center border-t border-(--ui-border) text-sm md:grid-cols-[44px_minmax(0,1fr)_150px_150px_112px_52px]"
                  :class="selected.has(n.id) ? 'bg-(--ui-bg-elevated)' : 'hover:bg-(--ui-bg-muted)'"
                >
                  <span role="gridcell" class="flex justify-center"><UCheckbox :model-value="selected.has(n.id)" :aria-label="$t('drive.selectItem', { name: n.name })" @update:model-value="toggle(n.id)" /></span>
                  <span role="gridcell" class="flex min-w-0 items-center gap-3.5 ps-3">
                    <span class="grid size-10 shrink-0 place-items-center overflow-hidden rounded-[10px] bg-(--ui-bg-elevated)">
                      <img v-if="n.thumb" :src="n.thumb" alt="" class="size-full object-cover" loading="lazy">
                      <DriveIcon v-else :node="n" />
                    </span>
                    <button type="button" class="min-w-0 flex-1 rounded-md text-start" @click="show(n)">
                      <span class="flex items-center gap-2">
                        <span class="truncate text-[15px] font-semibold text-(--ui-text-highlighted)">{{ n.name }}</span>
                        <UIcon v-if="n.shared" name="i-lucide-users" class="size-3.5 shrink-0 text-(--ui-text-dimmed)" :aria-label="$t('drive.sharedBadge')" />
                      </span>
                      <span class="block truncate text-[13px] text-(--ui-text-dimmed)">{{ where(n) }}</span>
                    </button>
                  </span>
                  <span role="gridcell" class="hidden items-center gap-2 md:flex">
                    <span class="grid size-[22px] place-items-center rounded-full bg-(image:--cloudy-avatar-gradient) text-[9px] font-semibold text-white" aria-hidden="true">{{ (session?.user.full_name || '?').split(/\s+/).map((w) => w[0]).slice(0, 2).join('').toUpperCase() }}</span>
                    {{ $t('drive.me') }}
                  </span>
                  <span role="gridcell" class="hidden text-(--ui-text-muted) md:block">{{ day(n.updated_at) }}</span>
                  <span role="gridcell" class="pe-4 text-end tabular-nums text-(--ui-text-muted)">{{ f.bytes(n.size) }}</span>
                  <span role="gridcell" class="flex justify-center">
                    <UDropdownMenu :items="menu(n)" :content="{ align: 'end' }">
                      <UButton icon="i-lucide-ellipsis" size="sm" color="neutral" variant="ghost" :aria-label="$t('drive.actions.more', { name: n.name })" />
                    </UDropdownMenu>
                  </span>
                </div>
              </div>
            </div>
          </section>
        </template>
      </div>
  </HomeFrame>
</template>
