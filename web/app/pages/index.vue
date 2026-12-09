<script setup lang="ts">
import type { AppId, AppStatus, DriveNode, LensAsset, Usage } from '~/utils/types'

// Cloudy's home (design 06-accueil): greeting, the apps, the latest photos, storage and recent files.
// Every block shows real data of this account and is left out when the app is not available to it.
definePageMeta({ layout: 'app' })
const { t, locale } = useI18n()
useHead({ title: () => t('shell.home') })
const { session } = useSession()
const api = useApi()
const lens = useLens()
const drive = useDrive()
const f = useFormat()
const counts = useAppCounts()

const APPS: AppId[] = ['lens', 'drive']
const statuses = ref<Record<string, AppStatus | null>>({ lens: null, drive: null })
const usage = ref<Usage | null>(null)
const photos = ref<LensAsset[] | null>(null)
const recent = ref<DriveNode[] | null>(null)

const splash = useSplash()
onMounted(async () => {
  const s = session.value
  // Home's figures are what the start-up logo waits for.
  const [ls, ds, use, ph, rc] = await splash.hold(Promise.allSettled([
    s?.apps.lens ? api.get<AppStatus>('/lens/status') : Promise.resolve(null),
    s?.apps.drive ? api.get<AppStatus>('/drive/status') : Promise.resolve(null),
    api.get<Usage>('/storage/usage'),
    s?.apps.lens ? lens.recent() : Promise.resolve(null),
    s?.apps.drive ? drive.collection('recent') : Promise.resolve(null),
  ]))
  statuses.value = { lens: ls.status === 'fulfilled' ? ls.value : null, drive: ds.status === 'fulfilled' ? ds.value : null }
  usage.value = use.status === 'fulfilled' ? use.value : null
  photos.value = ph.status === 'fulfilled' && ph.value ? ph.value.items.slice(0, 5) : []
  recent.value = rc.status === 'fulfilled' && rc.value ? rc.value.items.slice(0, 4) : []
  counts.refresh()
})

const firstName = computed(() => session.value?.user.full_name.split(/\s+/)[0] || session.value?.user.email || '')
const today = computed(() => new Date().toLocaleDateString(locale.value, { weekday: 'long', day: 'numeric', month: 'long' }))
const lensOk = computed(() => !!session.value?.apps.lens && statuses.value.lens?.ready !== false)
const driveOk = computed(() => !!session.value?.apps.drive && statuses.value.drive?.ready !== false)
const percent = computed(() => (usage.value?.quota_bytes ? Math.min(100, (usage.value.used_bytes / usage.value.quota_bytes) * 100) : null))
// Storage split as in the design: Lens, Drive, and bytes waiting for garbage collection when there are some.
const parts = computed(() => {
  const u = usage.value
  if (!u?.by_app) return []
  return [
    { key: 'lens', label: t('home.split', { app: 'Lens', size: f.bytes(u.by_app.lens) }), bytes: u.by_app.lens, color: 'var(--cloudy-lens-gradient)', dot: 'var(--cloudy-lens-fill)' },
    { key: 'drive', label: t('home.split', { app: 'Drive', size: f.bytes(u.by_app.drive) }), bytes: u.by_app.drive, color: 'var(--cloudy-drive-fill)', dot: 'var(--cloudy-drive-fill)' },
    { key: 'other', label: t('home.waiting', { size: f.bytes(u.by_app.other) }), bytes: u.by_app.other, color: 'var(--ui-border-accented)', dot: 'var(--ui-border-accented)' },
  ].filter((p) => p.bytes > 0 || p.key !== 'other')
})
const total = computed(() => parts.value.reduce((a, p) => a + p.bytes, 0))
// Under each app: what it holds (design: "46 photos", "5 dossiers").
const tileNotes = computed(() => ({
  lens: counts.lens.value ? t('home.lensItems', counts.lens.value.photos) : undefined,
  drive: counts.drive.value ? t('home.driveFolders', counts.drive.value.folders) : undefined,
}))
function recentMeta(n: DriveNode) {
  const when = t('home.modifiedShort', { when: f.relative(n.updated_at) })
  if (n.kind === 'folder') return `${t('home.folder')} · ${when}`
  return n.favorite ? `${t('home.starred')} · ${when}` : t('home.modified', { when: f.relative(n.updated_at) })
}
const card = 'flex flex-col gap-[18px] rounded-[22px] border border-(--ui-border) bg-(--ui-bg) p-6'
const heading = 'text-lg font-semibold tracking-[-0.01em] text-(--ui-text-highlighted)'
const open = 'ms-auto inline-flex h-[34px] items-center gap-1.5 self-center rounded-[9px] px-2.5 text-sm font-semibold text-(--ui-text-highlighted) transition-colors hover:bg-(--ui-bg-elevated) focus-visible:outline-2 focus-visible:outline-(--ui-primary)'
const mosaic = 'grid grid-cols-4 grid-rows-[repeat(2,110px)] gap-2 sm:grid-rows-[repeat(2,150px)]'
function fileLink(n: DriveNode) {
  return n.kind === 'folder' ? `/drive/folders/${n.id}` : { path: n.parent_id ? `/drive/folders/${n.parent_id}` : '/drive', query: { preview: n.id } }
}
</script>

<template>
  <!-- Values from the design's prototype (08-prototypes/web, Home): 30 px between blocks, 46 px greeting,
       104 px app icons that rise on hover, a 4-column photo mosaic of 150 px rows, 22 px cards. -->
  <HomeFrame>
    <div v-if="session" class="flex flex-col gap-[30px]">
      <div class="flex flex-col gap-2">
        <p class="text-[13px] font-semibold uppercase tracking-[0.08em] text-(--ui-text-dimmed)">{{ today }}</p>
        <h1 class="font-title text-[34px] font-semibold leading-[1.05] tracking-[-0.035em] text-(--ui-text-highlighted) sm:text-[46px]">{{ $t('launcher.greeting', { name: firstName }) }}</h1>
        <p class="text-[17px] text-(--ui-text-muted)">{{ $t('launcher.subtitle') }}</p>
      </div>

      <ul class="flex flex-wrap gap-6 py-1" :aria-label="$t('shell.sections.apps')">
        <li v-for="app in APPS" :key="app"><AppTile :app="app" :allowed="session.apps[app]" :status="statuses[app] ?? null" :note="tileNotes[app]" /></li>
      </ul>

      <div class="flex flex-wrap items-start gap-6">
        <section v-if="lensOk" :class="card" class="min-w-0 flex-[2_1_560px]" aria-labelledby="home-photos">
          <div class="flex items-baseline gap-2.5">
            <h2 id="home-photos" :class="heading">{{ $t('home.latestPhotos') }}</h2>
            <span class="text-sm text-(--ui-text-dimmed)">Lens</span>
            <NuxtLink to="/lens" :class="open">{{ $t('home.openApp', { app: 'Lens' }) }}<UIcon name="i-lucide-arrow-right" class="size-4 rtl:rotate-180" /></NuxtLink>
          </div>
          <div v-if="!photos" :class="mosaic"><USkeleton class="col-span-2 row-span-2 rounded-xl" /><USkeleton v-for="i in 4" :key="i" class="rounded-xl" /></div>
          <p v-else-if="!photos.length" class="py-12 text-center text-sm text-(--ui-text-muted)">{{ $t('home.noPhotos') }}</p>
          <div v-else :class="mosaic">
            <NuxtLink
              v-for="(p, i) in photos"
              :key="p.id"
              :to="`/lens?asset=${p.id}`"
              class="ph block rounded-xl bg-(--ui-bg-elevated) focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-(--ui-primary)"
              :class="i === 0 ? 'col-span-2 row-span-2' : ''"
              :aria-label="$t('home.openPhoto', { name: p.filename })"
            >
              <img v-if="p.thumb" :src="p.thumb" alt="" class="size-full object-cover" loading="lazy">
            </NuxtLink>
          </div>
        </section>

        <div class="flex min-w-0 flex-[1_1_320px] flex-col gap-6" :class="lensOk ? '' : 'lg:flex-row'">
          <section v-if="usage" :class="card" class="flex-1" aria-labelledby="home-storage">
            <div class="flex items-baseline gap-2">
              <h2 id="home-storage" :class="heading">{{ $t('launcher.storageTotal') }}</h2>
              <NuxtLink to="/storage" :class="open">{{ $t('home.manageStorage') }}<UIcon name="i-lucide-arrow-right" class="size-4 rtl:rotate-180" /></NuxtLink>
            </div>
            <p class="flex flex-wrap items-baseline gap-2">
              <span class="font-title text-[34px] font-semibold leading-none tracking-[-0.03em] text-(--ui-text-highlighted)">{{ f.bytes(usage.used_bytes) }}</span>
              <span class="text-sm text-(--ui-text-dimmed)">{{ usage.quota_bytes ? $t('home.ofQuota', { quota: f.bytes(usage.quota_bytes) }) : $t('home.used') }}</span>
            </p>
            <!-- With a quota the bar is the quota; without one it is the account's own total. -->
            <div
              v-if="total > 0"
              class="flex h-2.5 gap-0.5 overflow-hidden rounded-full"
              :class="percent !== null ? 'bg-(--ui-bg-accented)' : ''"
              role="img"
              :aria-label="$t('home.splitLabel', { parts: parts.map((p) => p.label).join(', ') })"
            >
              <span
                v-for="p in parts.filter((x) => x.bytes > 0)"
                :key="p.key"
                class="h-full"
                :style="{ flexGrow: percent !== null ? 0 : p.bytes, width: percent !== null ? `${(p.bytes / usage.quota_bytes!) * 100}%` : undefined, minWidth: '4px', background: p.color }"
              />
            </div>
            <ul v-if="total > 0" class="flex flex-wrap gap-x-4.5 gap-y-1 text-[13.5px] text-(--ui-text-muted)">
              <li v-for="p in parts" :key="p.key" class="flex items-center gap-1.5"><span class="size-2 rounded-full" :style="{ background: p.dot }" aria-hidden="true" />{{ p.label }}</li>
            </ul>
            <p class="flex flex-wrap items-center gap-x-1.5 gap-y-1 text-[13.5px]" :class="usage.storage.ready ? 'text-(--ui-success)' : 'text-(--ui-warning)'">
              <UIcon :name="usage.storage.ready ? 'i-lucide-circle-check' : 'i-lucide-triangle-alert'" class="size-4 shrink-0" />
              <span>{{ usage.storage.ready ? $t('launcher.storageReady') : $t('launcher.storageNotReady') }}</span>
              <span v-if="!usage.quota_bytes" class="text-(--ui-text-dimmed)">· {{ $t('launcher.unlimited') }}</span>
            </p>
          </section>

          <section v-if="driveOk" :class="card" class="flex-1" aria-labelledby="home-recent">
            <div class="flex items-baseline gap-2.5">
              <h2 id="home-recent" :class="heading">{{ $t('home.recent') }}</h2>
              <span class="text-sm text-(--ui-text-dimmed)">Drive</span>
              <NuxtLink to="/drive" :class="open">{{ $t('home.openApp', { app: 'Drive' }) }}<UIcon name="i-lucide-arrow-right" class="size-4 rtl:rotate-180" /></NuxtLink>
            </div>
            <div v-if="!recent" class="space-y-2"><USkeleton v-for="i in 3" :key="i" class="h-14 rounded-xl" /></div>
            <p v-else-if="!recent.length" class="py-8 text-center text-sm text-(--ui-text-muted)">{{ $t('home.noRecent') }}</p>
            <ul v-else class="divide-y divide-(--ui-border)">
              <li v-for="n in recent" :key="n.id">
                <NuxtLink :to="fileLink(n)" class="flex items-center gap-3 rounded-xl py-3 focus-visible:outline-2 focus-visible:outline-(--ui-primary)">
                  <DriveIcon :node="n" size="md" />
                  <span class="min-w-0 flex-1">
                    <span class="block truncate text-[15px] font-semibold text-(--ui-text-highlighted)">{{ n.name }}</span>
                    <span class="block truncate text-[13px] text-(--ui-text-dimmed)">{{ recentMeta(n) }}</span>
                  </span>
                  <UIcon name="i-lucide-chevron-right" class="size-4 shrink-0 text-(--ui-text-dimmed) rtl:rotate-180" />
                </NuxtLink>
              </li>
            </ul>
          </section>
        </div>
      </div>
    </div>
  </HomeFrame>
</template>
