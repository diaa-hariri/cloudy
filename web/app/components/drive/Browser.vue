<script setup lang="ts">
import { createReusableTemplate } from '@vueuse/core'
import type { ContextMenuItem } from '@nuxt/ui'
import type { ScanHandoff } from '~/utils/scanprefill'
import { isProblem } from '~/utils/problem'
import type { DriveGrant, DriveNode } from '~/utils/types'
import { DEFAULT_FOLDER_TONE, DRIVE_FILTERS, FILTER_ICON, FOLDER_TONES, fileKind, matchesFilter, type DriveFilter, type Tone } from '~/utils/files'

// One Drive listing: a folder, a collection (shared, recent, favorites, trash) or search results.
const props = defineProps<{ mode: 'folder' | 'shared' | 'recent' | 'favorites' | 'trash' | 'search'; folderId?: string; query?: string }>()

const { t } = useI18n()
const drive = useDrive()
const uploads = useUploads()
const f = useFormat()
const errorText = useErrorText()
const toast = useToast()
const router = useRouter()
const { session } = useSession()

const folder = ref<DriveNode | null>(null)
const items = ref<DriveNode[] | null>(null)
const loadError = ref('')
const layout = useCookie<'list' | 'grid'>('cloudy_drive_layout', { default: () => 'list', sameSite: 'strict' })
// One table template for every list (folders, files, collections): defined once in the template below.
const [DefineRows, ReuseRows] = createReusableTemplate<{ items: DriveNode[]; label: string }>()
const sort = ref<'name' | 'updated' | 'size'>('name')
const descending = ref(false)
const selected = ref(new Set<string>())
let anchor: string | null = null

// "Modified" is the file's own time (D-176), falling back to when it changed in Drive.
const modifiedAt = (i: DriveNode) => i.file_modified_at || i.updated_at
let loadToken = 0
async function load() {
  loadError.value = ''
  const token = ++loadToken
  try {
    if (props.mode === 'folder') {
      const id = props.folderId || (await drive.root()).id
      const order = descending.value ? 'desc' : 'asc'
      const by = sort.value === 'updated' ? 'modified' : sort.value
      const r = await drive.children(id, by, order)
      if (token !== loadToken) return
      folder.value = r.folder
      items.value = r.items
      // Large folders arrive in pages of 500: the first shows at once, the rest follow in order.
      let next = r.next_offset
      while (next != null) {
        const page = await drive.children(id, by, order, next)
        if (token !== loadToken) return
        items.value = [...(items.value || []), ...page.items]
        next = page.next_offset
      }
    } else if (props.mode === 'search') {
      items.value = props.query?.trim() ? (await drive.search(props.query.trim())).items : []
    } else {
      items.value = (await drive.collection(props.mode)).items
    }
  } catch (e) {
    loadError.value = errorText(e, { not_found: t('drive.notFound') })
  }
}
// The first listing is what the start-up or space-switch logo waits for.
const splash = useSplash()
watch(() => [props.mode, props.folderId, props.query, sort.value, descending.value], () => {
  selected.value = new Set()
  splash.hold(load())
}, { immediate: true })
watch(drive.revision, load)
// Deep link to a file (?preview=<id>, from Home's recent files): open it once the folder is listed.
const route = useRoute()
watch(items, (list) => {
  const id = route.query.preview
  if (typeof id !== 'string' || !list) return
  const item = list.find((i) => i.id === id && i.kind === 'file')
  if (item) {
    preview.value = item
    router.replace({ query: { ...route.query, preview: undefined } })
  }
})

const canEdit = computed(() => props.mode === 'folder' && folder.value && folder.value.role !== 'viewer' && !folder.value.trashed)
const sorted = computed(() => {
  if (!items.value || props.mode === 'folder') return items.value || []
  const list = [...items.value]
  const dir = descending.value ? -1 : 1
  list.sort((a, b) => {
    if (a.kind !== b.kind) return a.kind === 'folder' ? -1 : 1
    if (sort.value === 'size') return (a.size - b.size) * dir
    if (sort.value === 'updated') return (modifiedAt(a) < modifiedAt(b) ? -1 : 1) * dir
    return a.name.localeCompare(b.name) * dir
  })
  return list
})

// --- selection -----------------------------------------------------------------------------------------
const selection = computed(() => sorted.value.filter((i) => selected.value.has(i.id)))
function select(item: DriveNode, e?: MouseEvent | KeyboardEvent) {
  const next = new Set(selected.value)
  if (e && (e.metaKey || e.ctrlKey)) {
    next.has(item.id) ? next.delete(item.id) : next.add(item.id)
  } else if (e && e.shiftKey && anchor) {
    const ids = sorted.value.map((i) => i.id)
    const [a, b] = [ids.indexOf(anchor), ids.indexOf(item.id)].sort((x, y) => x - y) as [number, number]
    ids.slice(a, b + 1).forEach((id) => next.add(id))
  } else {
    next.clear()
    next.add(item.id)
  }
  anchor = item.id
  selected.value = next
}
function toggle(item: DriveNode) {
  const next = new Set(selected.value)
  next.has(item.id) ? next.delete(item.id) : next.add(item.id)
  selected.value = next
}

// --- opening -------------------------------------------------------------------------------------------
const preview = ref<DriveNode | null>(null)
const details = ref<DriveNode | null>(null)
function open(item: DriveNode) {
  if (props.mode === 'trash') return (details.value = item)
  if (item.kind === 'folder') return router.push(`/drive/folders/${item.id}`)
  preview.value = item
}
// One file downloads as itself; a folder or several items as one ZIP.
async function download(items: DriveNode[]) {
  try {
    if (items.length === 1 && items[0]!.kind === 'file') await downloadNode(drive, items[0]!.id)
    else startDownload((await drive.archive(items.map((i) => i.id))).url)
  } catch (e) {
    toast.add({ title: errorText(e), color: 'error' })
  }
}

// --- actions -------------------------------------------------------------------------------------------
const naming = ref<{ mode: 'folder' | 'rename'; item?: DriveNode } | null>(null)
const moving = ref<{ items: DriveNode[]; copy: boolean } | null>(null)
const sharing = ref<DriveNode | null>(null)
const confirmDelete = ref<DriveNode[] | null>(null)
const confirmEmpty = ref(false)

async function act(fn: () => Promise<unknown>, done?: string) {
  try {
    await fn()
    if (done) toast.add({ title: done, color: 'success', icon: 'i-lucide-circle-check' })
  } catch (e) {
    toast.add({
      title: errorText(e, {
        name_conflict: t('drive.errors.nameConflict'),
        drive_forbidden: t('drive.errors.forbidden'),
        cross_space_move: t('drive.errors.crossSpace'),
        move_into_itself: t('drive.errors.intoItself'),
        copy_needs_download: t('drive.errors.copyOthers'),
        too_many_items: t('drive.errors.tooMany'),
        too_deep: t('drive.errors.tooDeep'),
      }),
      color: 'error',
    })
  } finally {
    drive.changed()
  }
}
const trashItems = async (list: DriveNode[]) => {
  const trashed: DriveNode[] = []
  await act(async () => {
    for (const i of list) {
      await drive.trash(i.id)
      trashed.push(i)
    }
    selected.value = new Set()
  })
  if (!trashed.length) return
  // Undo puts them back where they were (the trash keeps their place).
  toast.add({
    title: t('drive.done.trashed', { count: trashed.length }),
    color: 'success',
    icon: 'i-lucide-circle-check',
    actions: [{ label: t('common.undo'), icon: 'i-lucide-undo-2', color: 'neutral', variant: 'outline', onClick: () => { void restoreItems(trashed) } }],
  })
}
const restoreItems = (list: DriveNode[]) =>
  act(async () => {
    for (const i of list) await drive.restore(i.id)
    selected.value = new Set()
  }, t('drive.done.restored', { count: list.length }))
const deleteItems = (list: DriveNode[]) =>
  act(async () => {
    for (const i of list) await drive.remove(i.id)
    selected.value = new Set()
    confirmDelete.value = null
  }, t('drive.done.deleted', { count: list.length }))
const favorite = (item: DriveNode) => act(() => drive.favorite(item.id, !item.favorite))
// The same request as the iPhone: the colour with the version the list showed (D-114).
const recolor = (item: DriveNode, color: Tone) => {
  if ((item.color || DEFAULT_FOLDER_TONE) !== color) void act(() => drive.update(item.id, { color, version: item.metadata_version }))
}
const moveTo = (list: DriveNode[], target: string, copy: boolean) =>
  act(async () => {
    for (const i of list) {
      if (copy) await drive.copy(i.id, target)
      else if (i.parent_id !== target) await drive.update(i.id, { parent_id: target })
    }
    moving.value = null
    selected.value = new Set()
  }, copy ? t('drive.done.copied', { count: list.length }) : t('drive.done.moved', { count: list.length }))

function menu(item: DriveNode): ContextMenuItem[][] {
  if (props.mode === 'trash') {
    return [
      [{ label: t('drive.actions.restore'), icon: 'i-lucide-undo-2', onSelect: () => restoreItems([item]) }],
      item.role === 'owner' ? [{ label: t('drive.actions.deleteForever'), icon: 'i-lucide-trash', color: 'error' as const, onSelect: () => (confirmDelete.value = [item]) }] : [],
    ]
  }
  const edit = item.role !== 'viewer'
  return [
    [
      { label: item.kind === 'folder' ? t('drive.actions.open') : t('drive.actions.preview'), icon: 'i-lucide-eye', onSelect: () => open(item) },
      { label: item.kind === 'file' ? t('drive.actions.download') : t('drive.actions.downloadZip'), icon: 'i-lucide-download', onSelect: () => download([item]) },
    ],
    [
      ...(item.role === 'owner' ? [{ label: t('drive.actions.share'), icon: 'i-lucide-user-plus', onSelect: () => (sharing.value = item) }] : []),
      { label: item.favorite ? t('drive.actions.unstar') : t('drive.actions.star'), icon: item.favorite ? 'i-lucide-star-off' : 'i-lucide-star', onSelect: () => favorite(item) },
      ...(edit ? [{ label: t('drive.actions.rename'), icon: 'i-lucide-pencil', kbds: ['F2'], onSelect: () => (naming.value = { mode: 'rename', item }) }] : []),
      ...(edit ? [{ label: t('drive.actions.move'), icon: 'i-lucide-folder-input', onSelect: () => (moving.value = { items: [item], copy: false }) }] : []),
      ...(edit && item.kind === 'folder'
        ? [{
            label: t('drive.actions.color'),
            icon: 'i-lucide-palette',
            children: [FOLDER_TONES.map((c) => ({
              label: t(`drive.colors.${c}`),
              type: 'checkbox' as const,
              checked: (item.color || DEFAULT_FOLDER_TONE) === c,
              onSelect: () => recolor(item, c),
            }))],
          }]
        : []),
      { label: t('drive.actions.copy'), icon: 'i-lucide-copy', onSelect: () => (moving.value = { items: [item], copy: true }) },
      { label: t('drive.actions.details'), icon: 'i-lucide-info', onSelect: () => (details.value = item) },
    ],
    scanActions(item),
    edit ? [{ label: t('drive.actions.trash'), icon: 'i-lucide-trash-2', color: 'error' as const, kbds: ['delete'], onSelect: () => trashItems([item]) }] : [],
  ].filter((g) => g.length)
}
// Smart Scan (D-192): a scanned letter or bill already in Drive becomes an appointment or a reminder that links to it
// (never copied). Offered on PDFs and pictures when Agenda or Tempo is available to this person.
const scanning = ref<{ item: DriveNode; app: 'agenda' | 'tempo' } | null>(null)
const smartScan = useSmartScan()
function scanActions(item: DriveNode): ContextMenuItem[] {
  const ct = item.content_type || ''
  if (item.kind !== 'file' || !(ct === 'application/pdf' || ct.startsWith('image/'))) return []
  const can = (app: 'agenda' | 'tempo') => !!session.value?.apps[app] && session.value?.app_states?.[app] !== false
  return [
    ...(can('agenda') ? [{ label: t('scan.toAgenda'), icon: 'i-lucide-calendar-plus', onSelect: () => (scanning.value = { item, app: 'agenda' }) }] : []),
    ...(can('tempo') ? [{ label: t('scan.toTempo'), icon: 'i-lucide-alarm-clock-plus', onSelect: () => (scanning.value = { item, app: 'tempo' }) }] : []),
  ]
}
function scanReview(h: ScanHandoff) {
  smartScan.handoff.value = h
  navigateTo(`/${h.app}`)
}
const contextTarget = ref<DriveNode | null>(null)
const contextItems = computed(() => (contextTarget.value ? menu(contextTarget.value) : []))
function onContext(item: DriveNode) {
  contextTarget.value = item
  if (!selected.value.has(item.id)) select(item)
}

// --- keyboard ------------------------------------------------------------------------------------------
function onKey(e: KeyboardEvent) {
  const target = e.target as HTMLElement
  if (target.closest('input, textarea, [role="dialog"]')) return
  const list = selection.value
  if ((e.metaKey || e.ctrlKey) && e.key === 'a') {
    e.preventDefault()
    selected.value = new Set(sorted.value.map((i) => i.id))
  } else if (e.key === 'Escape') {
    selected.value = new Set()
  } else if ((e.key === 'Delete' || e.key === 'Backspace') && list.length && props.mode !== 'trash' && list.every((i) => i.role !== 'viewer')) {
    e.preventDefault()
    trashItems(list)
  } else if (e.key === 'F2' && list.length === 1 && list[0]!.role !== 'viewer' && props.mode !== 'trash') {
    e.preventDefault()
    naming.value = { mode: 'rename', item: list[0] }
  }
}
onMounted(() => window.addEventListener('keydown', onKey))
onBeforeUnmount(() => window.removeEventListener('keydown', onKey))

// --- drag and drop -------------------------------------------------------------------------------------
const dropping = ref(false)
const dropTarget = ref<string | null>(null)
let depth = 0
const DRAG_TYPE = 'application/x-cloudy-drive-items'
function isFiles(e: DragEvent) {
  return e.dataTransfer?.types.includes('Files') ?? false
}
function onDragEnter(e: DragEvent) {
  if (!canEdit.value || !isFiles(e)) return
  depth++
  dropping.value = true
}
function onDragLeave(e: DragEvent) {
  if (!isFiles(e)) return
  if (--depth <= 0) {
    depth = 0
    dropping.value = false
  }
}
async function onDrop(e: DragEvent, targetId?: string) {
  depth = 0
  dropping.value = false
  dropTarget.value = null
  const into = targetId || folder.value?.id
  if (!into || !e.dataTransfer) return
  const moved = e.dataTransfer.getData(DRAG_TYPE)
  if (moved) {
    const ids: string[] = JSON.parse(moved)
    const list = (items.value || []).filter((i) => ids.includes(i.id) && i.id !== into)
    if (list.length) moveTo(list, into, false)
    return
  }
  if (!canEdit.value) return
  const entries = [...e.dataTransfer.items].map((i) => i.webkitGetAsEntry?.()).filter(Boolean) as FileSystemEntry[]
  if (entries.some((x) => x.isDirectory)) await uploadEntries(entries, into)
  else uploads.add([...e.dataTransfer.files], into)
}
function onItemDragStart(e: DragEvent, item: DriveNode) {
  if (item.role === 'viewer' || props.mode !== 'folder') return e.preventDefault()
  const ids = selected.value.has(item.id) ? [...selected.value] : [item.id]
  e.dataTransfer!.setData(DRAG_TYPE, JSON.stringify(ids))
  e.dataTransfer!.effectAllowed = 'move'
}
function onItemDragOver(e: DragEvent, item: DriveNode) {
  if (item.kind !== 'folder' || item.role === 'viewer') return
  if (!e.dataTransfer?.types.includes(DRAG_TYPE) && !isFiles(e)) return
  e.preventDefault()
  dropTarget.value = item.id
}

// Folder uploads: create the folder tree (reusing folders that already exist), then queue the files.
async function ensureFolder(parent: string, name: string): Promise<string> {
  try {
    return (await drive.createFolder(parent, name)).id
  } catch (e) {
    if (isProblem(e, 'name_conflict') && typeof e.extra.existing_id === 'string') return e.extra.existing_id
    throw e
  }
}
async function uploadEntries(entries: FileSystemEntry[], parent: string) {
  try {
    for (const entry of entries) {
      if (entry.isFile) {
        const file = await new Promise<File>((res, rej) => (entry as FileSystemFileEntry).file(res, rej))
        uploads.add([file], parent)
      } else if (entry.isDirectory) {
        const id = await ensureFolder(parent, entry.name)
        const reader = (entry as FileSystemDirectoryEntry).createReader()
        let batch: FileSystemEntry[]
        const all: FileSystemEntry[] = []
        do {
          batch = await new Promise((res, rej) => reader.readEntries(res, rej))
          all.push(...batch)
        } while (batch.length)
        await uploadEntries(all, id)
      }
    }
  } catch (e) {
    toast.add({ title: errorText(e), color: 'error' })
  }
  drive.changed()
}
const fileInput = ref<HTMLInputElement | null>(null)
const folderInput = ref<HTMLInputElement | null>(null)
async function onPick(e: Event, folders: boolean) {
  const input = e.target as HTMLInputElement
  const files = [...(input.files || [])]
  input.value = ''
  if (!folder.value || !files.length) return
  if (!folders) return uploads.add(files, folder.value.id)
  // <input webkitdirectory>: paths like "Photos/2024/a.jpg".
  const cache = new Map<string, string>([['', folder.value.id]])
  try {
    for (const file of files) {
      const parts = (file.webkitRelativePath || file.name).split('/')
      let path = ''
      let parent = folder.value.id
      for (const part of parts.slice(0, -1)) {
        const next = path ? `${path}/${part}` : part
        if (!cache.has(next)) cache.set(next, await ensureFolder(parent, part))
        parent = cache.get(next)!
        path = next
      }
      uploads.add([file], parent)
    }
  } catch (e) {
    toast.add({ title: errorText(e), color: 'error' })
  }
  drive.changed()
}

const newItems = computed(() => [
  [
    { label: t('drive.actions.newFolder'), icon: 'i-lucide-folder-plus', onSelect: () => (naming.value = { mode: 'folder' }) },
  ],
  [
    { label: t('drive.actions.uploadFiles'), icon: 'i-lucide-file-up', onSelect: () => fileInput.value?.click() },
    { label: t('drive.actions.uploadFolder'), icon: 'i-lucide-folder-up', onSelect: () => folderInput.value?.click() },
  ],
  // Smart Scan (D-192): pages scanned here are kept in this folder as one searchable PDF.
  [{ label: t('scan.scanHere'), icon: 'i-lucide-scan-text', onSelect: () => (scanningHere.value = true) }],
])
const scanningHere = ref(false)
function scannedHere(node: string) {
  drive.changed()
  toast.add({ title: t('scan.savedInDrive'), icon: 'i-lucide-folder-check', actions: [{ label: t('drive.actions.preview'), onClick: () => router.replace({ query: { ...route.query, preview: node } }) }] })
}
const sortItems = computed(() => [
  (['name', 'updated', 'size'] as const).map((k) => ({
    label: t(`drive.sort.${k}`),
    type: 'checkbox' as const,
    checked: sort.value === k,
    onSelect: () => (sort.value === k ? (descending.value = !descending.value) : ((sort.value = k), (descending.value = k !== 'name'))),
  })),
])

const title = computed(() =>
  props.mode === 'folder'
    ? folder.value?.is_root
      ? t('drive.nav.mine')
      : folder.value?.name || ''
    : props.mode === 'search'
      ? t('drive.searchResults', { q: props.query })
      : t(`drive.nav.${props.mode === 'shared' ? 'shared' : props.mode}`),
)
useHead({ title: () => title.value || t('apps.drive.name') })
const emptyText = computed(() => (props.mode === 'search' && !props.query?.trim() ? t('drive.searchPrompt') : t(`drive.empty.${props.mode}`)))
const emptyIcon = computed(() => ({ folder: 'i-lucide-folder-open', shared: 'i-lucide-users', recent: 'i-lucide-clock', favorites: 'i-lucide-star', trash: 'i-lucide-trash-2', search: 'i-lucide-search-x' })[props.mode])


// --- design layout ---------------------------------------------------------------------------------------
const filter = ref<DriveFilter>('all')
watch(() => [props.mode, props.folderId, props.query], () => (filter.value = 'all'))
const isRoot = computed(() => props.mode === 'folder' && !!folder.value?.is_root)
const showFilters = computed(() => isRoot.value || ['search', 'recent', 'favorites', 'shared'].includes(props.mode))
const visible = computed(() => sorted.value.filter((i) => matchesFilter(fileKind(i), filter.value)))
const folders = computed(() => visible.value.filter((i) => i.kind === 'folder'))
const files = computed(() => visible.value.filter((i) => i.kind === 'file'))
// My Drive (wide screens) and the grid show sections: Reprendre, Dossiers, Fichiers. One switch (`layout`)
// draws all of them as cards (grid) or as lists; other list views are one table, and phones list My Drive
// as rows (design 07-drive-fichiers).
const phone = usePhone()
const sections = computed(() => (isRoot.value && !phone.value) || layout.value === 'grid')
const phoneQuery = ref('')
function phoneSearch() {
  const q = phoneQuery.value.trim()
  if (q) navigateTo({ path: '/drive/search', query: { q } })
}

// "Reprendre": the latest files the caller changed (My Drive, no filter).
const resume = ref<DriveNode[]>([])
watch([isRoot, () => drive.revision.value], async ([root]) => {
  resume.value = root ? ((await drive.collection('recent').catch(() => ({ items: [] }))).items.filter((n) => n.kind === 'file').slice(0, 4)) : []
}, { immediate: true })

const me = computed(() => session.value?.user.email)
const initials = (name: string | null | undefined) => (name || '?').split(/[\s@.]+/).filter(Boolean).map((w) => w[0]).slice(0, 2).join('').toUpperCase()
const AVATARS = ['linear-gradient(135deg,#FFBE4A,#EE4E2B)', 'linear-gradient(135deg,#34CFA8,#08786C)', 'linear-gradient(135deg,#E2408F,#7A5CFF)', 'linear-gradient(135deg,#7A98FF,#2B36C9)']
function avatar(email: string | undefined) {
  if (!email || email === me.value) return 'var(--cloudy-avatar-gradient)'
  let h = 0
  for (const c of email) h = (h * 31 + c.charCodeAt(0)) >>> 0
  return AVATARS[h % AVATARS.length]
}
const ownerName = (i: DriveNode) => (i.owner.email === me.value ? t('drive.me') : i.owner.name || i.owner.email)
const where = (i: DriveNode) => (i.location || []).map((c) => (c.is_root ? t('drive.nav.mine') : c.name)).join(' › ')
const showWhere = computed(() => props.mode !== 'folder')
const modifiedBy = (i: DriveNode) =>
  !i.updated_by || i.updated_by === session.value?.user.full_name
    ? t('drive.youModified', { when: f.brief(i.updated_at) })
    : t('drive.someoneModified', { name: i.updated_by.split(' ')[0], when: f.brief(i.updated_at) })

const meta = computed(() => {
  if (!items.value) return ''
  if (props.mode === 'folder' && folder.value) {
    const c = folder.value.content
    if (isRoot.value) {
      const nf = items.value.filter((i) => i.kind === 'folder').length
      return [t('drive.foldersCount', nf), t('drive.filesCount', items.value.length - nf), f.bytes(c?.bytes ?? 0)].join(' · ')
    }
    return [t('drive.itemsCount', items.value.length), f.bytes(c?.bytes ?? 0), t('drive.modifiedWhen', { when: f.short(folder.value.updated_at).toLowerCase() })].join(' · ')
  }
  if (props.mode === 'search') return t('drive.searchMeta', items.value.length)
  return t('drive.itemsCount', items.value.length)
})
const heading = computed(() => (props.mode === 'search' ? t('drive.searchTitle', { q: props.query?.trim() || '' }) : title.value))

// Who a folder is shared with (owner) or who shared it (others), for the header pill.
const grants = ref<DriveGrant[]>([])
watch(folder, async (n) => {
  grants.value = n && !n.is_root && n.shared && n.role === 'owner' ? (await drive.grants(n.id).catch(() => ({ grants: [] }))).grants : []
})
const sharePill = computed(() => {
  const n = folder.value
  if (!n || n.is_root) return null
  if (n.owner.email !== me.value) return { label: t('drive.sharedBy', { name: n.owner.name || n.owner.email }), people: [n.owner.email] }
  if (!grants.value.length) return null
  const names = grants.value.map((g) => (g.name || g.email).split(' ')[0])
  return { label: t('drive.sharedWith', { names: names.join(', ') }), people: grants.value.map((g) => g.email) }
})
const selectionAllStarred = computed(() => selection.value.length > 0 && selection.value.every((i) => i.favorite))
const starSelection = () =>
  act(async () => {
    const on = !selectionAllStarred.value
    for (const i of selection.value) await drive.favorite(i.id, on)
    selected.value = new Set()
  })
</script>

<template>
  <DriveFrame :selecting="selection.length > 0">
    <!-- The list (design 42): one table of the given items. Used for the folders and the files of My Drive's
         sections and for every other listing, so all of them select, open, drag and act the same way. -->
    <DefineRows v-slot="{ items, label }">
            <div role="grid" :aria-label="label" class="overflow-hidden rounded-[20px] border border-(--ui-border) bg-(--ui-bg)">
              <div role="row" class="grid h-11 grid-cols-[44px_minmax(0,1fr)_88px_44px] items-center text-xs font-semibold uppercase tracking-[0.05em] text-(--ui-text-dimmed) md:grid-cols-[44px_minmax(0,1fr)_150px_150px_112px_52px]">
                <span role="columnheader" class="flex justify-center">
                  <UCheckbox
                    :model-value="items.length > 0 && items.every((i) => selected.has(i.id))"
                    :aria-label="$t('drive.selectAll')"
                    @update:model-value="(v: boolean | 'indeterminate') => (selected = v ? new Set(items.map((i) => i.id)) : new Set())"
                  />
                </span>
                <span role="columnheader" class="ps-3">{{ $t('drive.columns.name') }}</span>
                <span role="columnheader" class="hidden md:block">{{ $t('drive.columns.owner') }}</span>
                <span role="columnheader" class="hidden md:block">{{ mode === 'trash' ? $t('drive.columns.trashed') : $t('drive.columns.updated') }}</span>
                <span role="columnheader" class="pe-4 text-end">{{ $t('drive.columns.size') }}</span>
                <span role="columnheader"><span class="sr-only">{{ $t('drive.actions.moreLabel') }}</span></span>
              </div>
              <div
                v-for="item in items"
                :key="item.id"
                role="row"
                tabindex="0"
                :aria-selected="selected.has(item.id)"
                :draggable="mode === 'folder' && item.role !== 'viewer'"
                class="group grid min-h-[63px] cursor-default grid-cols-[44px_minmax(0,1fr)_88px_44px] items-center border-t border-(--ui-border) text-sm outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-(--ui-primary) md:grid-cols-[44px_minmax(0,1fr)_150px_150px_112px_52px]"
                :class="[selected.has(item.id) ? 'bg-(--ui-bg-elevated)' : 'hover:bg-(--ui-bg-muted)', dropTarget === item.id ? 'ring-2 ring-inset ring-(--ui-primary)' : '']"
                @click="select(item, $event)"
                @dblclick="open(item)"
                @keydown.enter="open(item)"
                @keydown.space.prevent="toggle(item)"
                @contextmenu="onContext(item)"
                @dragstart="onItemDragStart($event, item)"
                @dragover="onItemDragOver($event, item)"
                @dragleave="dropTarget = null"
                @drop.prevent.stop="item.kind === 'folder' && onDrop($event, item.id)"
              >
                <span role="gridcell" class="flex justify-center"><UCheckbox :model-value="selected.has(item.id)" :aria-label="$t('drive.selectItem', { name: item.name })" @click.stop @update:model-value="toggle(item)" /></span>
                <div role="gridcell" class="flex min-w-0 items-center gap-3.5 ps-3">
                  <span v-if="item.thumb" class="size-10 shrink-0 overflow-hidden rounded-[10px] bg-(--ui-bg-elevated)"><img :src="item.thumb" alt="" loading="lazy" decoding="async" class="size-full object-cover" draggable="false"></span>
                  <DriveIcon v-else :node="item" />
                  <span class="min-w-0 flex-1">
                    <span class="flex items-center gap-2">
                      <span class="truncate text-[15px] font-semibold text-(--ui-text-highlighted)"><bdi>{{ item.name }}</bdi></span>
                      <UIcon v-if="item.favorite" name="i-lucide-star" class="size-3.5 shrink-0 text-amber-500" :aria-label="$t('drive.actions.star')" />
                      <UIcon v-if="item.shared" name="i-lucide-users" class="size-3.5 shrink-0 text-(--ui-text-dimmed)" :aria-label="$t('drive.sharedBadge')" />
                    </span>
                    <span v-if="showWhere && where(item)" class="block truncate text-[13px] text-(--ui-text-dimmed)">{{ where(item) }}</span>
                  </span>
                </div>
                <span role="gridcell" class="hidden min-w-0 items-center gap-2 md:flex">
                  <span class="grid size-[22px] shrink-0 place-items-center rounded-full text-[9px] font-semibold text-white" :style="{ background: avatar(item.owner.email) }" aria-hidden="true">{{ initials(item.owner.name || item.owner.email) }}</span>
                  <span class="truncate">{{ ownerName(item) }}</span>
                </span>
                <span role="gridcell" class="hidden truncate text-(--ui-text-muted) md:block">{{ f.short(mode === 'trash' ? item.trashed_at : modifiedAt(item)) }}</span>
                <span role="gridcell" class="pe-4 text-end tabular-nums text-(--ui-text-muted)">{{ item.kind === 'folder' ? $t('drive.itemsCount', item.items ?? 0) : f.bytes(item.size) }}</span>
                <span role="gridcell" class="flex justify-center">
                  <UDropdownMenu :items="menu(item)" :content="{ align: 'end' }">
                    <UButton icon="i-lucide-ellipsis" size="sm" color="neutral" variant="ghost" :aria-label="$t('drive.actions.more', { name: item.name })" @click.stop />
                  </UDropdownMenu>
                </span>
              </div>
            </div>
    </DefineRows>
    <!-- Top bar (design 40): sort, list or grid, New. -->
    <template #actions>
      <UDropdownMenu :items="sortItems">
        <UButton icon="i-lucide-arrow-up-down" color="neutral" variant="outline" size="lg" class="hidden rounded-control md:inline-flex"><span class="sr-only">{{ $t('drive.sort.label') }}: </span>{{ $t(`drive.sort.${sort}`) }}</UButton>
      </UDropdownMenu>
      <div class="hidden h-11 items-center gap-0.5 rounded-control border border-(--ui-border) bg-(--ui-bg) p-0.5 md:flex" role="group" :aria-label="$t('drive.layout.label')">
        <button
          v-for="l in (['list', 'grid'] as const)"
          :key="l"
          type="button"
          class="grid size-9 place-items-center rounded-[9px] transition-colors"
          :class="layout === l ? 'bg-(--ui-primary) text-(--ui-text-inverted)' : 'text-(--ui-text) hover:bg-(--ui-bg-elevated)'"
          :aria-pressed="layout === l"
          :aria-label="$t(`drive.layout.${l}`)"
          @click="layout = l"
        >
          <UIcon :name="l === 'list' ? 'i-lucide-list' : 'i-lucide-layout-grid'" class="size-[18px]" />
        </button>
      </div>
      <UDropdownMenu v-if="canEdit" :items="newItems" :content="{ align: 'end' }">
        <UButton icon="i-lucide-plus" size="lg" class="rounded-control px-4 shadow-[0_6px_16px_var(--cloudy-shadow)]">{{ $t('drive.actions.new') }}</UButton>
      </UDropdownMenu>
    </template>

    <!-- Phones (design 07-drive-fichiers): "New" is a floating button. -->
    <template v-if="canEdit" #fab>
      <UDropdownMenu :items="newItems" :content="{ align: 'end', side: 'top' }">
        <UButton icon="i-lucide-plus" size="xl" square class="size-14 justify-center rounded-2xl shadow-[0_12px_28px_var(--cloudy-shadow)]" :aria-label="$t('drive.actions.new')" />
      </UDropdownMenu>
    </template>

    <!-- Selection bar (design 54): replaces the top bar while items are selected. -->
    <template #selection>
      <div class="flex min-w-0 flex-1 items-center gap-2" role="toolbar" :aria-label="$t('drive.selected', { count: selection.length })">
        <UButton icon="i-lucide-x" color="neutral" variant="ghost" size="lg" :aria-label="$t('drive.clearSelection')" @click="selected = new Set()" />
        <span class="me-auto truncate font-title text-xl font-semibold tracking-[-0.02em] text-(--ui-text-highlighted)">{{ $t('drive.selectedTitle', selection.length) }}</span>
        <template v-if="mode === 'trash'">
          <UButton color="neutral" variant="ghost" icon="i-lucide-undo-2" @click="restoreItems(selection)">{{ $t('drive.actions.restore') }}</UButton>
          <UButton v-if="selection.every((i) => i.role === 'owner')" color="error" variant="ghost" icon="i-lucide-trash" @click="confirmDelete = selection">{{ $t('drive.actions.deleteForever') }}</UButton>
        </template>
        <template v-else>
          <UButton color="neutral" variant="ghost" icon="i-lucide-download" @click="download(selection)"><span class="hidden sm:inline">{{ $t('drive.actions.download') }}</span></UButton>
          <UButton v-if="selection.length === 1 && selection[0]!.role === 'owner'" color="neutral" variant="ghost" icon="i-lucide-user-plus" @click="sharing = selection[0]!"><span class="hidden sm:inline">{{ $t('drive.actions.share') }}</span></UButton>
          <UButton v-if="selection.every((i) => i.role !== 'viewer')" color="neutral" variant="ghost" icon="i-lucide-folder-input" @click="moving = { items: selection, copy: false }"><span class="hidden sm:inline">{{ $t('drive.actions.move') }}</span></UButton>
          <UButton color="neutral" variant="ghost" :icon="selectionAllStarred ? 'i-lucide-star-off' : 'i-lucide-star'" @click="starSelection"><span class="hidden sm:inline">{{ selectionAllStarred ? $t('drive.actions.unstar') : $t('drive.actions.star') }}</span></UButton>
          <UButton v-if="selection.every((i) => i.role !== 'viewer')" color="error" variant="ghost" icon="i-lucide-trash-2" @click="trashItems(selection)"><span class="hidden sm:inline">{{ $t('drive.actions.trash') }}</span></UButton>
        </template>
      </div>
    </template>

    <div
      class="relative flex min-h-[60vh] flex-col gap-[30px] pb-14"
      @dragenter="onDragEnter"
      @dragleave="onDragLeave"
      @dragover.prevent
      @drop.prevent="onDrop($event)"
      @click.self="selected = new Set()"
    >
      <div v-if="dropping" class="pointer-events-none absolute inset-0 z-20 grid place-items-center rounded-3xl border-2 border-dashed border-(--cloudy-drive-fill) bg-(--tint-ok)/40">
        <p class="flex items-center gap-2 rounded-xl bg-(--ui-bg) px-4 py-2 text-sm font-medium shadow"><UIcon name="i-lucide-upload" class="size-4" />{{ $t('drive.dropHere', { folder: title }) }}</p>
      </div>

      <!-- Header: path, title, what the folder holds, sharing. -->
      <header class="flex flex-col gap-4">
        <nav v-if="mode === 'folder' && folder?.breadcrumbs && !folder.is_root" class="-ms-2.5 flex min-w-0 flex-wrap items-center gap-0.5 text-[15px]" :aria-label="$t('drive.path')">
          <template v-for="(crumb, i) in folder.breadcrumbs" :key="crumb.id">
            <UIcon v-if="i" name="i-lucide-chevron-right" class="size-4 shrink-0 text-(--ui-text-dimmed) rtl:rotate-180" />
            <NuxtLink
              :to="crumb.is_root ? '/drive' : `/drive/folders/${crumb.id}`"
              class="truncate rounded-lg px-2.5 py-1 font-medium hover:bg-(--ui-bg-elevated)"
              :class="[i === folder.breadcrumbs.length - 1 ? 'font-semibold text-(--ui-text-highlighted)' : 'text-(--ui-text)', dropTarget === crumb.id ? 'ring-2 ring-(--ui-primary)' : '']"
              :aria-current="i === folder.breadcrumbs.length - 1 ? 'page' : undefined"
              @dragover.prevent="dropTarget = crumb.id"
              @dragleave="dropTarget = null"
              @drop.prevent="onDrop($event, crumb.id)"
            >
              {{ crumb.is_root ? $t('drive.nav.mine') : crumb.name }}
            </NuxtLink>
          </template>
        </nav>
        <div class="flex flex-wrap items-center gap-4">
          <DriveIcon v-if="mode === 'folder' && folder && !folder.is_root" :node="folder" size="lg" class="!size-16 !rounded-2xl" />
          <div class="min-w-0 flex-1">
            <h1 class="truncate font-title text-[34px] font-semibold leading-tight tracking-[-0.025em] text-(--ui-text-highlighted)">{{ heading }}</h1>
            <p v-if="meta" class="mt-1 text-[14.5px] text-(--ui-text-dimmed)">{{ meta }}</p>
          </div>
          <div v-if="mode === 'folder' && folder && !folder.is_root" class="flex flex-wrap items-center gap-2.5">
            <span v-if="sharePill" class="flex h-[38px] items-center gap-2 rounded-full border border-(--ui-border) bg-(--ui-bg) pe-3.5 ps-1.5 text-sm text-(--ui-text)">
              <span class="flex -space-x-1.5 rtl:space-x-reverse" aria-hidden="true">
                <span v-for="p in sharePill.people.slice(0, 3)" :key="p" class="grid size-[26px] place-items-center rounded-full text-[10px] font-semibold text-white ring-2 ring-(--ui-bg)" :style="{ background: avatar(p) }">{{ initials(p) }}</span>
              </span>
              {{ sharePill.label }}
            </span>
            <UButton v-if="folder.role === 'owner'" color="neutral" variant="outline" size="lg" icon="i-lucide-user-plus" class="rounded-control" @click="sharing = folder">{{ $t('drive.actions.share') }}</UButton>
            <UDropdownMenu :items="menu(folder).slice(1)" :content="{ align: 'end' }">
              <UButton color="neutral" variant="outline" size="lg" icon="i-lucide-ellipsis" class="rounded-control" :aria-label="$t('drive.actions.more', { name: folder.name })" />
            </UDropdownMenu>
          </div>
          <UButton v-if="mode === 'trash' && items?.length" color="error" variant="soft" size="lg" icon="i-lucide-trash" class="rounded-control" @click="confirmEmpty = true">{{ $t('drive.actions.emptyTrash') }}</UButton>
        </div>
        <form v-if="isRoot" role="search" class="sm:hidden" @submit.prevent="phoneSearch">
          <UInput v-model="phoneQuery" icon="i-lucide-search" size="xl" class="w-full" :placeholder="$t('shell.searchDrive')" :aria-label="$t('shell.searchDrive')" :ui="{ base: 'rounded-[14px] bg-(--ui-bg)' }" />
        </form>
        <div v-if="showFilters && items?.length" class="-mx-(--page-gutter) flex gap-2 overflow-x-auto px-(--page-gutter) pb-1 sm:mx-0 sm:flex-wrap sm:overflow-visible sm:px-0 sm:pb-0" role="group" :aria-label="$t('drive.filters.label')">
          <button
            v-for="k in DRIVE_FILTERS"
            :key="k"
            type="button"
            class="flex h-9 shrink-0 items-center gap-[7px] rounded-full border px-3.5 text-sm font-semibold transition-colors"
            :class="filter === k ? 'border-(--ui-primary) bg-(--ui-primary) text-(--ui-text-inverted)' : 'border-(--ui-border) bg-(--ui-bg) text-(--ui-text-highlighted) hover:bg-(--ui-bg-elevated)'"
            :aria-pressed="filter === k"
            @click="filter = k; selected = new Set()"
          >
            <UIcon :name="FILTER_ICON[k]" class="size-4" />{{ $t(`drive.filters.${k}`) }}
          </button>
        </div>
      </header>

      <DriveScanNames v-if="mode === 'folder' && folder" :folder-id="folder.id" :can-edit="!!canEdit" />
      <UAlert v-if="loadError" color="error" variant="subtle" icon="i-lucide-circle-alert" :title="loadError" :actions="[{ label: $t('common.retry'), onClick: load }]" />
      <div v-else-if="!items" class="space-y-2" role="status"><USkeleton v-for="i in 6" :key="i" class="h-14 rounded-xl" /></div>
      <AppEmptyState v-else-if="!sorted.length && mode === 'folder' && folder?.is_root" app="drive" :title="emptyText" :body="canEdit ? $t('drive.empty.hint') : undefined">
        <UButton v-if="canEdit" class="rounded-control" size="lg" icon="i-lucide-file-up" @click="fileInput?.click()">{{ $t('drive.actions.uploadFiles') }}</UButton>
      </AppEmptyState>
      <div v-else-if="!sorted.length" class="grid place-items-center rounded-3xl border border-dashed border-(--ui-border-accented) py-20 text-center">
        <UIcon :name="emptyIcon" class="size-10 text-(--ui-text-dimmed)" />
        <p class="mt-3 font-medium text-(--ui-text)">{{ emptyText }}</p>
        <p v-if="canEdit" class="mt-1 text-sm text-(--ui-text-muted)">{{ $t('drive.empty.hint') }}</p>
        <UButton v-if="canEdit" class="mt-4 rounded-control" size="lg" icon="i-lucide-file-up" @click="fileInput?.click()">{{ $t('drive.actions.uploadFiles') }}</UButton>
      </div>
      <p v-else-if="!visible.length" class="py-12 text-center text-sm text-(--ui-text-muted)">{{ $t('drive.filters.none') }}</p>

      <UContextMenu v-else :items="contextItems">
        <div class="flex flex-col gap-[30px]">
          <!-- Reprendre: the latest files changed (My Drive). -->
          <section v-if="isRoot && filter === 'all' && resume.length" class="flex flex-col gap-3" aria-labelledby="drive-resume">
            <h2 id="drive-resume" class="flex items-baseline gap-2.5 text-lg font-semibold tracking-[-0.01em] text-(--ui-text-highlighted)">
              {{ $t('drive.resume') }}<span class="text-sm font-normal text-(--ui-text-dimmed) max-sm:hidden">{{ $t('drive.resumeHint') }}</span>
            </h2>
            <ul v-if="layout === 'list' && !phone" class="divide-y divide-(--ui-border) overflow-hidden rounded-[20px] border border-(--ui-border) bg-(--ui-bg)">
              <li v-for="r in resume" :key="r.id">
                <button type="button" class="grid min-h-[63px] w-full grid-cols-[minmax(0,1fr)_auto] items-center gap-4 px-4 text-start text-sm outline-none hover:bg-(--ui-bg-muted) focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-(--ui-primary) md:grid-cols-[minmax(0,1fr)_150px_112px]" @click="open(r)">
                  <span class="flex min-w-0 items-center gap-3.5">
                    <span v-if="r.thumb" class="size-10 shrink-0 overflow-hidden rounded-[10px] bg-(--ui-bg-elevated)"><img :src="r.thumb" alt="" loading="lazy" decoding="async" class="size-full object-cover" draggable="false"></span>
                    <DriveIcon v-else :node="r" />
                    <span class="min-w-0">
                      <span class="block truncate text-[15px] font-semibold text-(--ui-text-highlighted)">{{ r.name }}</span>
                      <span class="mt-0.5 flex items-center gap-1.5 text-[13px] text-(--ui-text-dimmed)">
                        <span class="grid size-4 shrink-0 place-items-center rounded-full text-[7px] font-semibold text-white" :style="{ background: avatar(r.owner.email) }" aria-hidden="true">{{ initials(r.updated_by || r.owner.name) }}</span>
                        <span class="truncate">{{ modifiedBy(r) }}</span>
                      </span>
                    </span>
                  </span>
                  <span class="hidden truncate text-(--ui-text-muted) md:block">{{ f.short(r.updated_at) }}</span>
                  <span class="text-end tabular-nums text-(--ui-text-muted)">{{ f.bytes(r.size) }}</span>
                </button>
              </li>
            </ul>
            <ul v-else class="-mx-(--page-gutter) flex gap-3 overflow-x-auto px-(--page-gutter) pb-1 sm:mx-0 sm:grid sm:grid-cols-[repeat(auto-fill,minmax(220px,1fr))] sm:gap-4 sm:overflow-visible sm:px-0 sm:pb-0">
              <li v-for="r in resume" :key="r.id" class="w-[150px] shrink-0 sm:w-auto">
                <button type="button" class="group flex h-full w-full flex-col gap-2.5 rounded-[18px] border border-(--ui-border) bg-(--ui-bg) p-3 text-start transition-shadow hover:shadow-[0_8px_24px_var(--cloudy-shadow)] sm:p-2.5" @click="open(r)">
                  <DriveIcon :node="r" class="sm:hidden" />
                  <DriveCardPreview :node="r" class="max-sm:hidden" />
                  <span class="px-1 pb-1">
                    <span class="block truncate text-[15px] font-semibold text-(--ui-text-highlighted)">{{ r.name }}</span>
                    <span class="mt-0.5 flex items-center gap-1.5 text-[13px] text-(--ui-text-dimmed)">
                      <span class="grid size-4 shrink-0 place-items-center rounded-full text-[7px] font-semibold text-white" :style="{ background: avatar(r.owner.email) }" aria-hidden="true">{{ initials(r.updated_by || r.owner.name) }}</span>
                      <span class="truncate">{{ modifiedBy(r) }}</span>
                    </span>
                  </span>
                </button>
              </li>
            </ul>
          </section>

          <!-- Folders: cards in the grid, the table in the list (My Drive on wide screens, and the grid). -->
          <section v-if="sections && folders.length" class="flex flex-col gap-3" aria-labelledby="drive-folders">
            <h2 id="drive-folders" class="flex items-baseline gap-2.5 text-lg font-semibold tracking-[-0.01em] text-(--ui-text-highlighted)">
              {{ $t('drive.sections.folders') }}<span class="text-sm font-normal text-(--ui-text-dimmed)">{{ folders.length }}</span>
            </h2>
            <ReuseRows v-if="layout === 'list'" :items="folders" :label="$t('drive.sections.folders')" />
            <div v-else role="grid" :aria-label="$t('drive.sections.folders')" class="grid grid-cols-[repeat(auto-fill,minmax(220px,1fr))] gap-4">
              <div role="row" class="contents">
                <div
                  v-for="item in folders"
                  :key="item.id"
                  role="gridcell"
                  tabindex="0"
                  :aria-selected="selected.has(item.id)"
                  :aria-label="item.name"
                  :draggable="mode === 'folder' && item.role !== 'viewer'"
                  class="group relative flex cursor-default flex-col gap-2.5 rounded-[18px] border bg-(--ui-bg) p-2.5 outline-none transition-shadow focus-visible:ring-2 focus-visible:ring-(--ui-primary)"
                  :class="[selected.has(item.id) ? 'border-(--ui-primary) ring-1 ring-(--ui-primary)' : 'border-(--ui-border) hover:shadow-[0_8px_24px_var(--cloudy-shadow)]', dropTarget === item.id ? 'ring-2 ring-(--ui-primary)' : '']"
                  @click="select(item, $event)"
                  @dblclick="open(item)"
                  @keydown.enter="open(item)"
                  @keydown.space.prevent="toggle(item)"
                  @contextmenu="onContext(item)"
                  @dragstart="onItemDragStart($event, item)"
                  @dragover="onItemDragOver($event, item)"
                  @dragleave="dropTarget = null"
                  @drop.prevent.stop="onDrop($event, item.id)"
                >
                  <DriveCardPreview :node="item" />
                  <DriveSelectCircle :on="selected.has(item.id)" :visible="selection.length > 0" :label="$t('drive.selectItem', { name: item.name })" @toggle="toggle(item)" />
                  <div class="flex items-center gap-2.5 px-1 pb-0.5">
                    <DriveIcon :node="item" size="xs" />
                    <span class="min-w-0 flex-1">
                      <span class="block truncate text-[15px] font-semibold text-(--ui-text-highlighted)"><bdi>{{ item.name }}</bdi></span>
                      <span class="block truncate text-[13px] text-(--ui-text-dimmed)">{{ $t('drive.itemsCount', item.items ?? 0) }}</span>
                    </span>
                    <UDropdownMenu :items="menu(item)" :content="{ align: 'end' }">
                      <UButton icon="i-lucide-ellipsis" size="sm" color="neutral" variant="ghost" :aria-label="$t('drive.actions.more', { name: item.name })" @click.stop />
                    </UDropdownMenu>
                  </div>
                </div>
              </div>
            </div>
          </section>

          <section v-if="!sections || files.length" class="flex flex-col gap-3" :aria-labelledby="sections ? 'drive-files' : undefined">
            <h2 v-if="sections" id="drive-files" class="flex items-baseline gap-2.5 text-lg font-semibold tracking-[-0.01em] text-(--ui-text-highlighted)">
              {{ filter === 'all' ? $t('drive.sections.files') : $t('drive.sections.filesFiltered') }}<span class="text-sm font-normal text-(--ui-text-dimmed)">{{ files.length }}</span>
            </h2>

            <!-- Grid: files as cards. -->
            <div v-if="layout === 'grid'" role="grid" :aria-label="$t('drive.sections.files')" class="grid grid-cols-[repeat(auto-fill,minmax(220px,1fr))] gap-4">
              <div role="row" class="contents">
                <div
                  v-for="item in files"
                  :key="item.id"
                  role="gridcell"
                  tabindex="0"
                  :aria-selected="selected.has(item.id)"
                  :aria-label="item.name"
                  :draggable="mode === 'folder' && item.role !== 'viewer'"
                  class="group relative flex cursor-default flex-col gap-2.5 rounded-[18px] border bg-(--ui-bg) p-2.5 outline-none transition-shadow focus-visible:ring-2 focus-visible:ring-(--ui-primary)"
                  :class="selected.has(item.id) ? 'border-(--ui-primary) ring-1 ring-(--ui-primary)' : 'border-(--ui-border) hover:shadow-[0_8px_24px_var(--cloudy-shadow)]'"
                  @click="select(item, $event)"
                  @dblclick="open(item)"
                  @keydown.enter="open(item)"
                  @keydown.space.prevent="toggle(item)"
                  @contextmenu="onContext(item)"
                  @dragstart="onItemDragStart($event, item)"
                >
                  <DriveCardPreview :node="item" />
                  <DriveSelectCircle :on="selected.has(item.id)" :visible="selection.length > 0" :label="$t('drive.selectItem', { name: item.name })" @toggle="toggle(item)" />
                  <div class="flex items-center gap-2.5 px-1 pb-0.5">
                    <DriveIcon :node="item" size="xs" />
                    <span class="min-w-0 flex-1">
                      <span class="flex items-center gap-1.5">
                        <span class="truncate text-[15px] font-semibold text-(--ui-text-highlighted)"><bdi>{{ item.name }}</bdi></span>
                        <UIcon v-if="item.favorite" name="i-lucide-star" class="size-3.5 shrink-0 text-amber-500" :aria-label="$t('drive.actions.star')" />
                      </span>
                      <span class="block truncate text-[13px] text-(--ui-text-dimmed)">{{ f.bytes(item.size) }} · {{ f.short(mode === 'trash' ? item.trashed_at : modifiedAt(item)) }}</span>
                    </span>
                    <UDropdownMenu :items="menu(item)" :content="{ align: 'end' }">
                      <UButton icon="i-lucide-ellipsis" size="sm" color="neutral" variant="ghost" :aria-label="$t('drive.actions.more', { name: item.name })" @click.stop />
                    </UDropdownMenu>
                  </div>
                </div>
              </div>
            </div>

            <!-- List (design 42): one table, folders first (or the files, under their own heading). -->
            <ReuseRows v-else :items="sections ? files : visible" :label="sections ? $t('drive.sections.files') : title" />
          </section>
        </div>
      </UContextMenu>
    </div>

    <DriveNameDialog v-if="naming" :mode="naming.mode" :item="naming.item" :parent-id="folder?.id" :parent-name="folder?.is_root ? $t('drive.nav.mine') : folder?.name" @close="naming = null" />
    <DriveMoveDialog v-if="moving" :items="moving.items" :copy="moving.copy" @close="moving = null" @confirm="(target: string) => moveTo(moving!.items, target, moving!.copy)" />
    <DriveShareDialog v-if="sharing" :item="sharing" @close="sharing = null; load()" />
    <ScanDialog v-if="folder" v-model:open="scanningHere" source="drive" :folder="{ id: folder.id, name: folder.is_root ? $t('drive.nav.mine') : folder.name }" @review="scanReview" @saved-in-drive="scannedHere" />
    <ScanDialog v-if="scanning" :open="true" :source="scanning.app" :drive-file="scanning.item" @update:open="(v: boolean) => !v && (scanning = null)" @review="scanReview" />
    <DriveDetails v-if="details" :item="details" @close="details = null" @share="(n: DriveNode) => { details = null; sharing = n }" />
    <DrivePreview v-if="preview" :item="preview" :items="files" @close="preview = null" @navigate="(n: DriveNode) => (preview = n)" @share="(n: DriveNode) => (sharing = n)" />

    <UModal :open="!!confirmDelete" :title="$t('drive.confirm.deleteTitle', { count: confirmDelete?.length || 0 })" :description="$t('drive.confirm.deleteBody')" @update:open="(v: boolean) => !v && (confirmDelete = null)">
      <template #footer>
        <div class="flex w-full justify-end gap-2">
          <UButton color="neutral" variant="ghost" @click="confirmDelete = null">{{ $t('common.cancel') }}</UButton>
          <UButton color="error" icon="i-lucide-trash" @click="deleteItems(confirmDelete!)">{{ $t('drive.actions.deleteForever') }}</UButton>
        </div>
      </template>
    </UModal>
    <UModal v-model:open="confirmEmpty" :title="$t('drive.confirm.emptyTitle')" :description="$t('drive.confirm.emptyBody')">
      <template #footer>
        <div class="flex w-full justify-end gap-2">
          <UButton color="neutral" variant="ghost" @click="confirmEmpty = false">{{ $t('common.cancel') }}</UButton>
          <UButton color="error" icon="i-lucide-trash" @click="act(async () => { await drive.emptyTrash(); confirmEmpty = false }, $t('drive.done.emptied'))">{{ $t('drive.actions.emptyTrash') }}</UButton>
        </div>
      </template>
    </UModal>
    <!-- Kept outside the top bar: a selection replaces it, and the menus still open these pickers. -->
    <input ref="fileInput" type="file" multiple class="hidden" @change="onPick($event, false)">
    <input ref="folderInput" type="file" webkitdirectory class="hidden" @change="onPick($event, true)">
  </DriveFrame>
</template>
