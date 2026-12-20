<script setup lang="ts">
import { fileKind } from '~/utils/files'
import { createReusableTemplate } from '@vueuse/core'
import type { DriveGrant, DriveNode, DriveVersion } from '~/utils/types'

// An item's panel (design 44): Details (type, location, last change, owner and, for the owner, who has
// access), Activity (creation, versions, moves, trash, sharing, from the server's records) and, for files,
// Versions (download or restore). `inline` puts it beside the preview; otherwise it is a slide-over.
const [DefineBody, Body] = createReusableTemplate()
const props = defineProps<{ item: DriveNode; inline?: boolean; where?: { id: string; name: string; is_root: boolean }[] | null }>()
const emit = defineEmits<{ close: []; share: [node: DriveNode] }>()
const { t } = useI18n()
const drive = useDrive()
const f = useFormat()
const errorText = useErrorText()
const toast = useToast()

type Activity = { type: string; at: string; by: string | null }
const tab = ref<'details' | 'activity' | 'versions'>('details')
const versions = ref<DriveVersion[] | null>(null)
const activity = ref<Activity[] | null>(null)
const grants = ref<DriveGrant[]>([])
const crumbs = ref<{ id: string; name: string; is_root: boolean }[] | null>(null)

async function load() {
  versions.value = null
  activity.value = null
  grants.value = []
  const id = props.item.id
  const [v, a, g, n] = await Promise.all([
    props.item.kind === 'file' ? drive.versions(id).catch(() => ({ versions: [] })) : { versions: [] },
    drive.activity(id).catch(() => ({ activity: [] })),
    props.item.role === 'owner' ? drive.grants(id).catch(() => ({ grants: [] })) : { grants: [] },
    props.where ? null : drive.node(id).catch(() => null),
  ])
  if (id !== props.item.id) return
  versions.value = v.versions
  activity.value = a.activity
  grants.value = g.grants
  crumbs.value = props.where ?? n?.breadcrumbs?.slice(0, -1) ?? null
}
watch(() => [props.item.id, props.item.content_version, props.item.metadata_version], load, { immediate: true })
watch(() => props.item.kind, (k) => k !== 'file' && tab.value === 'versions' && (tab.value = 'details'))

async function restore(v: DriveVersion) {
  try {
    await drive.restoreVersion(props.item.id, v.id)
    toast.add({ title: t('drive.versions.restored', { n: v.number }), color: 'success', icon: 'i-lucide-circle-check' })
    drive.changed()
    load()
  } catch (e) {
    toast.add({ title: errorText(e, { drive_forbidden: t('drive.errors.forbidden') }), color: 'error' })
  }
}

const typeLabel = computed(() => (props.item.kind === 'folder' ? t('drive.folder') : t(`drive.kinds.${fileKind(props.item)}`)))
const location = computed(() => (crumbs.value?.length ? crumbs.value.map((c) => (c.is_root ? t('drive.nav.mine') : c.name)).join(' › ') : null))
const owner = computed(() => (props.item.role === 'owner' ? t('drive.details.ownerYou') : t('drive.details.ownerName', { name: props.item.owner.name || props.item.owner.email })))
const sharedWith = computed(() => {
  const names = grants.value.map((g) => g.name || g.email)
  if (!names.length) return props.item.role === 'owner' ? t('drive.details.private') : t('drive.details.yourAccess', { role: t(`drive.roles.${props.item.role}`) })
  return t('drive.details.sharedWith', { names: names.slice(0, 2).join(', ') + (names.length > 2 ? ` +${names.length - 2}` : '') })
})
const rows = computed(() => [
  { icon: props.item.kind === 'folder' ? 'i-lucide-folder' : 'i-lucide-file', title: props.item.kind === 'file' ? `${typeLabel.value}` : typeLabel.value, hint: props.item.kind === 'file' ? f.bytes(props.item.size) : t('drive.details.created', { when: f.short(props.item.created_at) }) },
  ...(location.value ? [{ icon: 'i-lucide-folder-open', title: location.value, hint: t('drive.details.location') }] : []),
  // The file's own dates (D-176), when known, then when it last changed in Drive.
  ...(props.item.kind === 'file' && props.item.file_modified_at ? [{ icon: 'i-lucide-file-clock', title: f.short(props.item.file_modified_at), hint: t('drive.details.fileModified') }] : []),
  ...(props.item.kind === 'file' && props.item.file_created_at ? [{ icon: 'i-lucide-calendar', title: f.short(props.item.file_created_at), hint: t('drive.details.fileCreated') }] : []),
  { icon: 'i-lucide-clock', title: f.short(props.item.updated_at), hint: props.item.updated_by ? t('drive.details.changedBy', { name: props.item.updated_by }) : t('drive.details.changedInDrive') },
  ...(props.item.source_kind === 'scan' ? [{ icon: 'i-lucide-scan-line', title: t('drive.details.scanned'), hint: t('drive.details.source') }] : []),
  { icon: 'i-lucide-users', title: owner.value, hint: sharedWith.value },
  ...(props.item.trashed ? [{ icon: 'i-lucide-trash-2', title: f.short(props.item.trashed_at), hint: t('drive.columns.trashed') }] : []),
])

const ACTIVITY_ICONS: Record<string, string> = {
  created: 'i-lucide-file-plus', updated: 'i-lucide-file-pen', item_moved: 'i-lucide-folder-input', item_trashed: 'i-lucide-trash-2',
  item_restored: 'i-lucide-undo-2', version_restored: 'i-lucide-history', item_copied: 'i-lucide-copy', shared: 'i-lucide-user-plus', unshared: 'i-lucide-user-minus',
}
const activityText = (a: Activity) => t(`drive.activity.${a.type}`, { name: a.by || t('drive.activity.someone') })
const initials = (s: string) => s.split(/[\s@.]+/).filter(Boolean).map((w) => w[0]).slice(0, 2).join('').toUpperCase()
const tabs = computed(() => [
  { value: 'details', label: t('drive.details.tabs.details') },
  { value: 'activity', label: t('drive.details.tabs.activity') },
  ...(props.item.kind === 'file' ? [{ value: 'versions', label: t('drive.details.tabs.versions') }] : []),
])
</script>

<template>
  <DefineBody>
    <div class="grid grid-cols-3 gap-1 rounded-xl bg-(--ui-bg-elevated) p-1" role="tablist" :aria-label="$t('drive.actions.details')">
      <button
        v-for="x in tabs"
        :key="x.value"
        type="button"
        role="tab"
        :aria-selected="tab === x.value"
        class="h-9 rounded-[10px] text-sm font-semibold transition-colors focus-visible:outline-2 focus-visible:outline-(--ui-primary)"
        :class="tab === x.value ? 'bg-(--ui-bg) text-(--ui-text-highlighted) shadow-sm' : 'text-(--ui-text-muted) hover:text-(--ui-text)'"
        @click="tab = x.value as typeof tab"
      >
        {{ x.label }}
      </button>
    </div>

    <div v-if="tab === 'details'" role="tabpanel" class="mt-3">
      <ul class="divide-y divide-(--ui-border)">
        <li v-for="r in rows" :key="r.icon" class="flex items-center gap-3 py-3">
          <span class="grid size-9 shrink-0 place-items-center rounded-lg bg-(--ui-bg-elevated) text-(--ui-text-muted)"><UIcon :name="r.icon" class="size-4" /></span>
          <span class="min-w-0">
            <span class="block truncate text-sm font-semibold text-(--ui-text-highlighted)">{{ r.title }}</span>
            <span class="block truncate text-xs text-(--ui-text-muted)">{{ r.hint }}</span>
          </span>
        </li>
      </ul>
      <template v-if="item.role === 'owner'">
        <h3 class="mt-3 text-xs font-semibold text-(--ui-text-muted)">{{ $t('drive.details.access') }}</h3>
        <ul class="mt-2 space-y-2.5">
          <li class="flex items-center gap-3 text-sm">
            <span class="grid size-7 place-items-center rounded-full bg-(image:--cloudy-avatar-gradient) text-[11px] font-semibold text-white">{{ initials(item.owner.name || item.owner.email) }}</span>
            <span class="min-w-0 flex-1 truncate">{{ $t('drive.me') }}</span>
            <span class="text-xs text-(--ui-text-muted)">{{ $t('drive.roles.owner') }}</span>
          </li>
          <li v-for="g in grants" :key="g.id" class="flex items-center gap-3 text-sm">
            <span class="grid size-7 place-items-center rounded-full bg-(--ui-bg-accented) text-[11px] font-semibold text-(--ui-text-highlighted)">{{ initials(g.name || g.email) }}</span>
            <span class="min-w-0 flex-1 truncate">{{ g.name || g.email }}</span>
            <span class="text-xs text-(--ui-text-muted)">{{ $t(`drive.roles.${g.role}`) }}</span>
          </li>
        </ul>
        <UButton v-if="!item.trashed" class="mt-4 justify-center rounded-control" block color="neutral" variant="outline" @click="emit('share', item)">{{ $t('drive.details.manageAccess') }}</UButton>
      </template>
    </div>

    <div v-else-if="tab === 'activity'" role="tabpanel" class="mt-3">
      <div v-if="!activity" class="space-y-2"><USkeleton v-for="i in 3" :key="i" class="h-12" /></div>
      <ol v-else class="divide-y divide-(--ui-border)">
        <li v-for="(a, i) in activity" :key="i" class="flex items-center gap-3 py-3">
          <span class="grid size-9 shrink-0 place-items-center rounded-lg bg-(--ui-bg-elevated) text-(--ui-text-muted)"><UIcon :name="ACTIVITY_ICONS[a.type] || 'i-lucide-activity'" class="size-4" /></span>
          <span class="min-w-0">
            <span class="block text-sm text-(--ui-text-highlighted)">{{ activityText(a) }}</span>
            <span class="block text-xs text-(--ui-text-muted)">{{ f.short(a.at) }}</span>
          </span>
        </li>
      </ol>
    </div>

    <div v-else role="tabpanel" class="mt-3">
      <div v-if="!versions" class="space-y-2"><USkeleton v-for="i in 2" :key="i" class="h-12" /></div>
      <ul v-else class="divide-y divide-(--ui-border)">
        <li v-for="v in versions" :key="v.id" class="flex items-center gap-3 py-3">
          <div class="min-w-0 flex-1">
            <p class="text-sm font-semibold text-(--ui-text-highlighted)">
              {{ $t('drive.versions.number', { n: v.number }) }}
              <UBadge v-if="v.current" size="sm" variant="subtle" class="ms-1">{{ $t('drive.versions.current') }}</UBadge>
            </p>
            <p class="truncate text-xs text-(--ui-text-muted)">{{ f.short(v.created_at) }} · {{ f.bytes(v.size) }}<span v-if="v.created_by"> · {{ v.created_by }}</span></p>
          </div>
          <UButton icon="i-lucide-download" size="sm" color="neutral" variant="ghost" :aria-label="$t('drive.versions.download', { n: v.number })" @click="downloadNode(drive, item.id, v.id)" />
          <UButton v-if="!v.current && item.role !== 'viewer' && !item.trashed" icon="i-lucide-history" size="sm" color="neutral" variant="ghost" :aria-label="$t('drive.versions.restore', { n: v.number })" @click="restore(v)" />
        </li>
      </ul>
    </div>
  </DefineBody>

  <aside v-if="inline" class="dark flex w-full shrink-0 flex-col overflow-y-auto bg-stratus-950 p-4 text-(--ui-text) lg:w-[360px] lg:border-s lg:border-white/10" :aria-label="$t('drive.actions.details')">
    <Body />
  </aside>
  <USlideover v-else :open="true" :title="item.name" side="right" @update:open="(v: boolean) => !v && emit('close')">
    <template #body><Body /></template>
  </USlideover>
</template>
