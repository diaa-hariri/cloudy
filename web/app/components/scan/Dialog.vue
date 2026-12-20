<script setup lang="ts">
import type { DriveNode } from '~/utils/types'
import { agendaPrefill, tempoPrefill } from '~/utils/scanprefill'
import type { ScanAnalysis, ScanApp, ScanHandoff, ScanPage, ScanSettings, ScanSource } from '~/utils/scanprefill'
import type { AgendaEvent } from '~/utils/types'

// Smart Scan (D-192): pages from the camera, pictures or a PDF (or a Drive file, from Drive), read on the server,
// then a short review: where it goes (Home suggests, the person chooses), which of several dates or instalments,
// whether to keep the original in Drive and where. The fields themselves are checked in Agenda's or Tempo's own
// form. Nothing is created until the person saves there; closing here ends the analysis and its temporary files.
// Every entry (Home, Agenda, Tempo, Drive) scans one page or several: add, check, reorder, turn, remove or retake
// pages; they are read as one document and kept as one searchable PDF. From a Drive folder, it is saved there.
// D-195: appointments the server found clear (date, time, title, not past, nobody ambiguous) are created in Agenda at
// once, all linked to the one original, with Open and Undo; only what stays unclear is reviewed in the form.
const props = defineProps<{ source: ScanSource; driveFile?: DriveNode | null; folder?: { id: string; name: string } | null }>()
const emit = defineEmits<{ review: [ScanHandoff]; savedInDrive: [node: string, folder: string]; created: [AgendaEvent[]] }>()
const open = defineModel<boolean>('open', { default: false })
const { t } = useI18n()
const scan = useSmartScan()
const errorText = useErrorText()
const toast = useToast()
const moments = useMoments()
const { session } = useSession()

type Step = 'pick' | 'working' | 'review' | 'done'
const step = ref<Step>('pick')
const pages = ref<{ file: File; turns: number; page: ScanPage | null }[]>([])
const pdf = computed(() => pages.value.length === 1 && pages.value[0]!.file.type === 'application/pdf')
const progress = ref(0)
const analysis = ref<ScanAnalysis | null>(null)
const failure = ref('')
const prefs = ref<ScanSettings | null>(null)
const destination = ref<ScanApp | null>(null)
const item = ref<number | null>(null)
const keep = ref(true)
const folder = ref<{ id: string; name: string } | null>(null)
const remember = ref(false)
const picking = ref(false)
const created = ref<AgendaEvent[]>([])
const concerns = ref<string | null>(null)
const undone = ref(false)
// Several appointments reviewed together (acceptance of 2026-12-20): tick all, several or one, correct each day and
// time; one original links them all. Past ones are saved as printed, without reminders.
type Row = { item: number; day: string; start: string; timeRead: boolean; selected: boolean }
const rows = ref<Row[]>([])
const reviewTitle = ref('')
const reviewPlace = ref('')
// A save that stopped: Retry sends the same appointments (same ids); for the original, saving without it by choice.
const trouble = ref<{ kind: 'auto' | 'reviewed'; original: boolean; message: string } | null>(null)
let savedDocument: string | null = null
let withoutOriginal = false
let abort: AbortController | null = null
let handedOver = false

function end() {
  abort?.abort()
  if (analysis.value && !handedOver) scan.discard(analysis.value.id)
  if (!handedOver) pages.value.forEach((p) => p.page?.url && URL.revokeObjectURL(p.page.url))
  analysis.value = null
}

function reset() {
  step.value = 'pick'
  pages.value = []
  progress.value = 0
  analysis.value = null
  failure.value = ''
  destination.value = null
  item.value = null
  handedOver = false
  created.value = []
  concerns.value = null
  undone.value = false
  rows.value = []
  trouble.value = null
  savedDocument = null
  withoutOriginal = false
}

// --- pages ---------------------------------------------------------------------------------------------------------
const camera = ref<HTMLInputElement | null>(null)
const chooser = ref<HTMLInputElement | null>(null)
const retaker = ref<HTMLInputElement | null>(null)
let retaking = -1
function retake(n: number) {
  retaking = n
  retaker.value?.click()
}
function retaken(e: Event) {
  const input = e.target as HTMLInputElement
  const file = input.files?.[0]
  input.value = ''
  const entry = pages.value[retaking]
  if (!file || !entry) return
  entry.file = file
  entry.turns = 0
  prepare(entry)
}
const MAX = 8
async function added(e: Event) {
  const input = e.target as HTMLInputElement
  const files = [...(input.files || [])]
  input.value = ''
  failure.value = ''
  const pdfs = files.filter((f) => f.type === 'application/pdf')
  if (pdfs.length && (pdfs.length > 1 || files.length > 1 || pages.value.length)) {
    failure.value = t('scan.onePdf')
    return
  }
  const pictures = files.filter((f) => f.type.startsWith('image/') || /\.(heic|heif)$/i.test(f.name))
  if (!pdfs.length && pictures.length !== files.length) failure.value = t('scan.unsupported')
  if (pages.value.length + pictures.length > MAX) failure.value = t('scan.tooMany', { n: MAX })
  if (pdfs.length) {
    pages.value = [{ file: pdfs[0]!, turns: 0, page: { blob: pdfs[0]!, type: 'application/pdf', w: 0, h: 0, url: null } }]
    return
  }
  for (const file of pictures.slice(0, MAX - pages.value.length)) {
    const entry = reactive({ file, turns: 0, page: null as ScanPage | null })
    pages.value.push(entry)
    prepare(entry)
  }
}
async function prepare(entry: { file: File; turns: number; page: ScanPage | null }) {
  try {
    const old = entry.page
    entry.page = await scan.preparePicture(entry.file, entry.turns)
    if (old?.url) URL.revokeObjectURL(old.url)
  } catch {
    pages.value = pages.value.filter((p) => p !== entry)
    failure.value = t('scan.unreadablePicture')
  }
}
function turn(n: number) {
  const entry = pages.value[n]!
  entry.turns = (entry.turns + 1) % 4
  prepare(entry)
}
function remove(n: number) {
  const [gone] = pages.value.splice(n, 1)
  if (gone?.page?.url) URL.revokeObjectURL(gone.page.url)
}
function move(n: number, by: number) {
  const to = n + by
  if (to < 0 || to >= pages.value.length) return
  const list = [...pages.value]
  ;[list[n], list[to]] = [list[to]!, list[n]!]
  pages.value = list
}
const ready = computed(() => pages.value.length > 0 && pages.value.every((p) => p.page))

// --- reading ---------------------------------------------------------------------------------------------------------
const appSource = computed<ScanSource>(() => props.source)
async function read() {
  step.value = 'working'
  failure.value = ''
  progress.value = 0
  abort = new AbortController()
  try {
    const [started, settings] = await Promise.all([
      props.driveFile
        ? scan.start(appSource.value, { driveFile: props.driveFile.id })
        : scan.start(appSource.value, { pages: pages.value.map((p) => p.page!) }, (f) => (progress.value = f)),
      session.value?.apps.drive ? scan.settings().catch(() => null) : Promise.resolve(null),
    ])
    analysis.value = started
    prefs.value = settings
    analysis.value = await scan.wait(started.id, (a) => (analysis.value = a), abort.signal)
    if (analysis.value.state === 'expired') throw new Error('expired')
    choose()
    step.value = 'review'
    if (autoReady.value.length) await createAtOnce()
  } catch (e) {
    if (!open.value) return
    failure.value = errorText(e, {
      unsupported_type: t('scan.unsupported'),
      file_too_large: t('drive.upload.tooLarge'),
      quota_exceeded: t('drive.upload.quota'),
      rate_limited: t('scan.rateLimited'),
      not_found: t('scan.fileGone'),
    })
    if ((e as Error).message === 'expired') failure.value = t('scan.expired')
    step.value = props.driveFile ? 'review' : 'pick'
  }
}

const result = computed(() => analysis.value?.result ?? null)
const found = computed(() => {
  const r = result.value
  if (!r || r.empty) return false
  const a = r.appointment
  const o = r.obligation
  return !!(a.date?.value || a.start?.value || a.items.length || o.suggested_due?.value || o.amount?.value != null || o.items.length || a.title?.value || o.title?.value)
})
// Where it can go: the apps this person can use, Drive only when the pages came from here (a Drive file is there).
const choices = computed<ScanApp[]>(() => (analysis.value?.destinations || []).filter((d) => d !== 'drive' || (!props.driveFile && (props.source === 'home' || props.source === 'drive'))))
const chooses = computed(() => props.source === 'home' || props.source === 'drive')
function choose() {
  const r = result.value
  const c = choices.value
  if (props.source === 'agenda' || props.source === 'tempo') destination.value = props.source
  else if (props.source === 'drive') destination.value = r?.classification.destination && r.classification.destination !== 'drive' && c.includes(r.classification.destination) && r.classification.confidence === 'high' ? r.classification.destination : 'drive'
  else destination.value = r?.classification.destination && c.includes(r.classification.destination) ? r.classification.destination : (c.find((x) => x !== 'drive') ?? c[0] ?? null)
  item.value = null
  keep.value = prefs.value?.save_original ?? false
  const saved = destination.value === 'agenda' ? prefs.value?.agenda_folder : destination.value === 'tempo' ? prefs.value?.tempo_folder : null
  folder.value = props.folder ?? (saved?.available ? { id: saved.id, name: saved.name || '' } : null)
  if (props.folder) keep.value = true
  remember.value = false
  prepareRows()
}
function prepareRows() {
  rows.value = []
  const a = analysis.value
  const r = a?.result
  if (!r || destination.value !== 'agenda' || (props.source !== 'agenda' && props.source !== 'home')) return
  if (r.appointment.items.length < 2 || autoReady.value.length) return
  rows.value = r.appointment.items.flatMap((it, i) => (it.date.value ? [{ item: i, day: it.date.value, start: it.start?.value || '09:00', timeRead: !!it.start?.value, selected: !!it.start?.value }] : []))
  if (rows.value.length < 2) rows.value = []
  reviewTitle.value = r.appointment.title?.value || ''
  reviewPlace.value = r.appointment.location?.value || ''
}
const several = computed(() => rows.value.length > 1 && destination.value === 'agenda')
const selectedRows = computed(() => rows.value.filter((r) => r.selected))
const allSelected = computed(() => rows.value.every((r) => r.selected))
function selectAll(on: boolean) {
  rows.value = rows.value.map((r) => ({ ...r, selected: on }))
}
const isPast = (day: string) => day < isoDay(new Date())
watch(destination, (d, old) => {
  if (!old || !d) return
  item.value = null
  prepareRows()
  const saved = d === 'agenda' ? prefs.value?.agenda_folder : d === 'tempo' ? prefs.value?.tempo_folder : null
  folder.value = props.folder ?? (saved?.available ? { id: saved.id, name: saved.name || '' } : null)
})
const suggestion = computed(() => {
  const r = result.value
  if (!r || chooses.value) return null
  const s = r.classification.suggestion
  return s && choices.value.includes(s) && s !== destination.value ? s : null
})
const items = computed(() => {
  const r = result.value
  if (!r || several.value) return []
  if (destination.value === 'agenda') return r.appointment.items.length > 1 ? r.appointment.items.map((i) => [moments.day(i.date.value!, true), i.start?.value ? moments.time(`2000-01-01T${i.start.value}`) : ''].filter(Boolean).join(' · ')) : []
  if (destination.value === 'tempo') return r.obligation.items.length > 1 ? r.obligation.items.map((i) => [moments.day(i.due_date.value!, true), i.amount?.value != null ? moments.money(i.amount.value, r.obligation.currency?.value || '') : ''].filter(Boolean).join(' · ')) : []
  return []
})
const canKeep = computed(() => !props.driveFile && !!prefs.value?.drive && pages.value.length > 0)
// Created at once: Agenda (or Home sending to Agenda), clear appointments, nothing of this document saved before.
const autoReady = computed(() => {
  const a = analysis.value
  const auto = a?.result?.appointment.auto
  if (!a || !auto || destination.value !== 'agenda' || a.duplicates.length) return []
  if (props.source !== 'agenda' && props.source !== 'home') return []
  return auto.ready
})
const reviewLeft = computed(() => (created.value.length && !undone.value && !rows.value.length ? analysis.value?.result?.appointment.auto?.review ?? [] : []))
const autoName = computed(() => {
  const d = analysis.value?.result?.document_name
  return d?.mode === 'auto' && d.name ? d.name : null
})
const people = ref<{ id: string; name: string }[]>([])
const concernsName = computed(() => people.value.find((p) => p.id === concerns.value)?.name ?? analysis.value?.result?.appointment.auto?.assignee?.name ?? '')

class OriginalFailed extends Error {
  constructor(readonly reason: unknown) {
    super('original')
  }
}
/** The original saved once in Drive when kept (a retry links the same file), or the Drive file read. */
async function documentId(): Promise<string | null> {
  if (props.driveFile) return props.driveFile.id
  if (!keep.value || !canKeep.value || withoutOriginal) return null
  if (savedDocument) return savedDocument
  try {
    const target = folder.value || (await rootFolder())
    if (remember.value && folder.value) await scan.saveSettings({ agenda_folder: target.id }).catch(() => undefined)
    const name = autoName.value || t('scan.fileName', { date: isoDay(new Date()) })
    savedDocument = await scan.saveOriginal({ pages: pages.value.map((p) => p.page!), text: analysis.value!.text || [], folder: target.id, folderName: target.name, name }, !!autoName.value)
    return savedDocument
  } catch (e) {
    throw new OriginalFailed(e)
  }
}
/** One request, all or none: the clear appointments (`auto`) or the ticked ones as corrected (`reviewed`). */
async function save(kind: 'auto' | 'reviewed') {
  const a = analysis.value!
  busy.value = true
  trouble.value = null
  try {
    const document = await documentId()
    const body: Record<string, unknown> = { scan: a.id, time_zone: deviceZone(), document }
    if (kind === 'reviewed') {
      const title = reviewTitle.value.trim()
      const location = reviewPlace.value.trim() || null
      body.reviewed = selectedRows.value.map((r) => ({ item: r.item, date: r.day, start: r.start, title, location }))
    }
    const out = await useApi().post<{ created: AgendaEvent[]; existing: AgendaEvent[]; concerns: string | null }>('/agenda/scan-appointments', body)
    created.value = [...out.created, ...out.existing].sort((x, y) => (x.start_at || '').localeCompare(y.start_at || ''))
    concerns.value = out.concerns
    if (out.concerns) people.value = (await useApi().get<{ people: { id: string; name: string }[] }>('/agenda/people').catch(() => ({ people: [] }))).people
    undone.value = false
    step.value = 'done'
    emit('created', created.value)
  } catch (e) {
    // Nothing was created (one request, all or none): pages and choices stay for Retry.
    trouble.value = e instanceof OriginalFailed
      ? { kind, original: true, message: t('scan.originalFailedHint', { reason: errorText(e.reason) }) }
      : { kind, original: false, message: errorText(e) }
  } finally {
    busy.value = false
  }
}
const createAtOnce = () => save('auto')
const saveReviewed = () => (selectedRows.value.length && reviewTitle.value.trim() && !busy.value ? save('reviewed') : undefined)
function retry() {
  const kind = trouble.value?.kind
  if (kind) void save(kind)
}
function saveWithout() {
  withoutOriginal = true
  retry()
}
async function undo() {
  busy.value = true
  try {
    for (const e of created.value) await useApi().del(`/agenda/events/${e.id}`)
    undone.value = true
    emit('created', [])
  } catch (e) {
    toast.add({ title: errorText(e), color: 'error' })
  } finally {
    busy.value = false
  }
}
function reviewRest() {
  const a = analysis.value
  const next = reviewLeft.value[0]
  if (!a || next === undefined) return
  handedOver = true
  open.value = false
  emit('review', { app: 'agenda', prefill: agendaPrefill(a, next, { document: created.value[0]?.document?.id ?? props.driveFile?.id ?? null, documentName: created.value[0]?.document?.name ?? null, original: null }) })
}
const whenText = (e: AgendaEvent) => (e.start_local ? `${moments.day(e.start_local.slice(0, 10), true)} · ${moments.time(e.start_local)}` : '')
async function rootFolder() {
  const root = await useDrive().root()
  return { id: root.id, name: t('drive.nav.mine') }
}

const busy = ref(false)
async function proceed() {
  const a = analysis.value
  if (!a || !destination.value) return
  busy.value = true
  try {
    const target = keep.value && canKeep.value ? folder.value || (await rootFolder()) : null
    if (target && remember.value && (destination.value === 'agenda' || destination.value === 'tempo')) {
      await scan.saveSettings({ [`${destination.value}_folder`]: target.id }).catch(() => undefined)
    }
    const name = autoName.value || t('scan.fileName', { date: isoDay(new Date()) })
    const text = analysis.value?.text || []
    const original = target ? { pages: pages.value.map((p) => p.page!), text, folder: target.id, folderName: target.name, name } : null
    if (destination.value === 'drive') {
      const home = props.folder || (await rootFolder())
      const where = original || { pages: pages.value.map((p) => p.page!), text, folder: home.id, folderName: home.name, name }
      const node = await scan.saveOriginal(where, !!autoName.value && !props.folder)
      open.value = false
      emit('savedInDrive', node, where.folder)
      return
    }
    const extra = { document: props.driveFile?.id ?? null, documentName: props.driveFile?.name ?? null, original }
    const handoff: ScanHandoff = destination.value === 'agenda'
      ? { app: 'agenda', prefill: agendaPrefill(a, item.value, extra) }
      : { app: 'tempo', prefill: tempoPrefill(a, item.value, extra) }
    handedOver = true
    open.value = false
    emit('review', handoff)
  } catch (e) {
    toast.add({ title: errorText(e), color: 'error' })
  } finally {
    busy.value = false
  }
}
const appName = (d: ScanApp) => t(`apps.${d}.name`)
const appIcon: Record<ScanApp, string> = { agenda: 'i-lucide-calendar', tempo: 'i-lucide-alarm-clock', drive: 'i-lucide-folder' }
const reading = computed(() => {
  const a = analysis.value
  if (!a || a.state === 'uploading') return t('scan.sending', { percent: Math.round(progress.value * 100) })
  return a.pages > 1 ? t('scan.readingPages', { done: a.pages_read, total: a.pages }) : t('scan.reading')
})
const kindText = computed(() => {
  const k = result.value?.classification.kind
  return k ? t(`scan.kind.${k}`, k) : ''
})
// Last, so that everything it uses is declared (a Drive file starts reading at once).
watch(open, async (v) => {
  if (v) {
    reset()
    if (props.driveFile) return read()
    return
  }
  end()
}, { immediate: true })
onBeforeUnmount(end)
</script>

<template>
  <UModal v-model:open="open" :title="$t('scan.title')" :description="driveFile ? driveFile.name : $t('scan.subtitle')" :ui="{ content: 'max-w-lg' }">
    <template #body>
      <!-- 1. Pages -->
      <div v-if="step === 'pick'" class="flex flex-col gap-4">
        <UAlert v-if="failure" color="error" variant="subtle" icon="i-lucide-circle-alert" :title="failure" />
        <div class="grid grid-cols-2 gap-3">
          <button type="button" class="flex min-h-24 flex-col items-center justify-center gap-2 rounded-2xl border border-dashed border-(--ui-border-accented) p-4 text-sm font-medium text-(--ui-text-highlighted) hover:bg-(--ui-bg-elevated) disabled:opacity-50" :disabled="pdf || pages.length >= MAX" @click="camera?.click()">
            <UIcon name="i-lucide-camera" class="size-6 text-(--cloudy-icon)" />{{ $t('scan.camera') }}
          </button>
          <button type="button" class="flex min-h-24 flex-col items-center justify-center gap-2 rounded-2xl border border-dashed border-(--ui-border-accented) p-4 text-sm font-medium text-(--ui-text-highlighted) hover:bg-(--ui-bg-elevated) disabled:opacity-50" :disabled="pdf || pages.length >= MAX" @click="chooser?.click()">
            <UIcon name="i-lucide-file-up" class="size-6 text-(--cloudy-icon)" />{{ $t('scan.files') }}
          </button>
        </div>
        <input ref="camera" type="file" accept="image/*" capture="environment" class="sr-only" tabindex="-1" aria-hidden="true" @change="added">
        <input ref="retaker" type="file" accept="image/*" capture="environment" class="sr-only" tabindex="-1" aria-hidden="true" @change="retaken">
        <input ref="chooser" type="file" accept="image/*,.heic,.heif,application/pdf" multiple class="sr-only" tabindex="-1" aria-hidden="true" @change="added">
        <p class="text-[13px] text-(--ui-text-muted)">{{ $t('scan.pagesHint', { n: MAX }) }}</p>
        <p v-if="source === 'agenda' || source === 'home'" class="flex items-start gap-2 rounded-2xl bg-(--ui-bg-elevated) p-3 text-[13px] text-(--ui-text)">
          <UIcon name="i-lucide-calendar-check" class="mt-0.5 size-4 shrink-0 text-(--cloudy-icon)" />{{ $t('scan.autoHint') }}
        </p>
        <ol v-if="pages.length" class="grid grid-cols-3 gap-3 sm:grid-cols-4" :aria-label="$t('scan.pages')">
          <li v-for="(p, n) in pages" :key="n" class="flex flex-col gap-1.5">
            <div class="relative flex aspect-[3/4] items-center justify-center overflow-hidden rounded-xl bg-(--ui-bg-elevated) ring-1 ring-(--ui-border)">
              <img v-if="p.page?.url" :src="p.page.url" :alt="$t('scan.pageN', { n: n + 1 })" class="size-full object-contain">
              <UIcon v-else-if="pdf" name="i-lucide-file-text" class="size-8 text-(--ui-text-muted)" />
              <UIcon v-else name="i-lucide-loader-circle" class="size-6 animate-spin text-(--ui-text-muted)" />
              <span class="absolute start-1.5 top-1.5 rounded-full bg-(--ui-bg) px-1.5 text-[11px] font-semibold">{{ n + 1 }}</span>
            </div>
            <p v-if="pdf" class="truncate text-[12px] text-(--ui-text-muted)"><bdi>{{ p.file.name }}</bdi></p>
            <div class="flex justify-center gap-0.5">
              <UButton v-if="!pdf" size="xs" color="neutral" variant="ghost" icon="i-lucide-rotate-cw" :aria-label="$t('scan.rotate', { n: n + 1 })" @click="turn(n)" />
              <UButton v-if="!pdf && pages.length > 1" size="xs" color="neutral" variant="ghost" icon="i-lucide-arrow-left" class="rtl:rotate-180" :disabled="n === 0" :aria-label="$t('scan.earlier', { n: n + 1 })" @click="move(n, -1)" />
              <UButton v-if="!pdf && pages.length > 1" size="xs" color="neutral" variant="ghost" icon="i-lucide-arrow-right" class="rtl:rotate-180" :disabled="n === pages.length - 1" :aria-label="$t('scan.later', { n: n + 1 })" @click="move(n, 1)" />
              <UButton v-if="!pdf" size="xs" color="neutral" variant="ghost" icon="i-lucide-camera" :aria-label="$t('scan.retake', { n: n + 1 })" @click="retake(n)" />
              <UButton size="xs" color="neutral" variant="ghost" icon="i-lucide-trash-2" :aria-label="$t('scan.removePage', { n: n + 1 })" @click="remove(n)" />
            </div>
          </li>
        </ol>
      </div>

      <!-- 2. Sending and reading -->
      <div v-else-if="step === 'working'" class="flex flex-col items-center gap-4 py-8 text-center" role="status" aria-live="polite">
        <UIcon name="i-lucide-scan-text" class="mi-pulse size-10 text-(--cloudy-icon)" />
        <p class="font-medium text-(--ui-text-highlighted)">{{ reading }}</p>
        <UProgress :model-value="analysis && analysis.state !== 'uploading' ? null : Math.round(progress * 100)" class="w-56" />
        <p class="text-[13px] text-(--ui-text-muted)">{{ $t('scan.private') }}</p>
      </div>

      <!-- 3. Created at once (D-195) -->
      <div v-else-if="step === 'done'" class="flex flex-col gap-3" role="status" aria-live="polite">
        <p class="flex items-center gap-2 font-medium text-(--ui-text-highlighted)">
          <UIcon :name="undone ? 'i-lucide-undo-2' : 'i-lucide-circle-check'" class="size-5 text-(--cloudy-icon)" />
          {{ undone ? $t('scan.autoUndone') : $t('scan.autoCreated', { n: created.length }, created.length) }}
        </p>
        <ul v-if="!undone" class="flex flex-col divide-y divide-(--ui-border) rounded-2xl border border-(--ui-border)">
          <li v-for="e in created" :key="e.id" class="flex items-center gap-3 p-3">
            <div class="min-w-0 flex-1">
              <p class="truncate text-sm font-medium text-(--ui-text-highlighted)"><bdi>{{ e.title }}</bdi></p>
              <p class="text-[13px] text-(--ui-text-muted)">{{ whenText(e) }}</p>
            </div>
            <UButton size="xs" color="neutral" variant="outline" :to="`/agenda?event=${e.id}`" :aria-label="$t('scan.openAppointment', { title: e.title })" @click="open = false">{{ $t('scan.openIt') }}</UButton>
          </li>
        </ul>
        <p v-if="!undone && concerns" class="text-[13px] text-(--ui-text-muted)">{{ $t('scan.autoFor', { name: concernsName }) }}</p>
        <p v-if="!undone && created[0]?.document" class="text-[13px] text-(--ui-text-muted)">{{ $t('scan.autoOriginal') }}</p>
        <p v-if="reviewLeft.length" class="text-[13px] text-(--fg-mem)">{{ $t('scan.autoReviewLeft', { n: reviewLeft.length }, reviewLeft.length) }}</p>
      </div>

      <!-- 4. Review -->
      <div v-else class="flex flex-col gap-4">
        <UAlert v-if="failure" color="error" variant="subtle" icon="i-lucide-circle-alert" :title="failure" />
        <p v-if="busy && several" class="sr-only" role="status">{{ $t('scan.saving') }}</p>
        <UAlert
          v-if="trouble"
          color="error"
          variant="subtle"
          icon="i-lucide-circle-alert"
          role="alert"
          :title="trouble.original ? $t('scan.originalFailed') : $t('scan.saveFailed')"
          :description="trouble.message"
          :actions="[
            { label: $t('scan.retry'), color: 'neutral', variant: 'outline', onClick: retry },
            ...(trouble.original ? [{ label: $t('scan.saveWithout'), color: 'neutral' as const, variant: 'ghost' as const, onClick: saveWithout }] : []),
          ]"
        />
        <template v-if="result">
          <UAlert
            v-for="d in analysis!.duplicates"
            :key="d.id"
            color="warning"
            variant="subtle"
            icon="i-lucide-copy"
            :title="$t('scan.duplicate', { app: appName(d.app), title: d.title || $t('scan.untitled') })"
            :actions="[{ label: $t('scan.openIt'), color: 'neutral', variant: 'outline', to: d.app === 'agenda' ? `/agenda?event=${d.id}` : `/tempo?item=${d.id}`, onClick: () => (open = false) }]"
          />
          <p v-if="!found" class="rounded-2xl bg-(--ui-bg-elevated) p-3 text-sm text-(--ui-text)">{{ result.empty ? $t('scan.nothingRead') : $t('scan.nothingFound') }}</p>
          <p v-else-if="kindText" class="text-sm text-(--ui-text-muted)">{{ $t('scan.looksLike', { kind: kindText }) }}<template v-if="result.pages > 1"> · {{ $t('scan.pagesRead', { n: result.pages }, result.pages) }}</template></p>
          <p v-if="result.unread_pages" class="text-[13px] text-(--fg-mem)">{{ $t('scan.unreadPages', { n: result.unread_pages }, result.unread_pages) }}</p>

          <fieldset v-if="chooses && choices.length > 1">
            <legend class="mb-2 text-sm font-medium text-(--ui-text-highlighted)">{{ $t('scan.whereTo') }}</legend>
            <div class="grid gap-2" :class="choices.length > 2 ? 'grid-cols-3' : 'grid-cols-2'" role="radiogroup">
              <button
                v-for="d in choices"
                :key="d"
                type="button"
                role="radio"
                :aria-checked="destination === d"
                class="flex flex-col items-center gap-1 rounded-2xl border p-3 text-sm"
                :class="destination === d ? 'border-(--ui-primary) bg-(--ui-bg-elevated) font-semibold text-(--ui-text-highlighted)' : 'border-(--ui-border) text-(--ui-text)'"
                @click="destination = d"
              >
                <UIcon :name="appIcon[d]" class="size-5" />{{ appName(d) }}
                <span v-if="result.classification.destination === d && found" class="text-[11.5px] font-normal text-(--ui-text-muted)">{{ $t('scan.suggested') }}</span>
              </button>
            </div>
          </fieldset>
          <UAlert
            v-if="suggestion"
            color="info"
            variant="subtle"
            icon="i-lucide-lightbulb"
            :title="$t(`scan.better.${suggestion}`)"
            :actions="[{ label: $t('scan.useApp', { app: appName(suggestion) }), color: 'neutral', variant: 'outline', onClick: () => (destination = suggestion) }]"
          />

          <fieldset v-if="several" class="flex flex-col gap-2" data-testid="scan-several">
            <div class="flex items-center justify-between gap-2">
              <legend class="text-sm font-semibold text-(--ui-text-highlighted)">{{ $t('scan.detected', { n: rows.length }, rows.length) }}</legend>
              <UButton size="sm" color="neutral" variant="link" @click="selectAll(!allSelected)">{{ allSelected ? $t('scan.selectNone') : $t('scan.selectAll') }}</UButton>
            </div>
            <p class="text-[13px] text-(--ui-text-muted)">{{ $t('scan.severalHint') }}</p>
            <div v-for="r in rows" :key="r.item" class="flex items-start gap-3 rounded-2xl border p-3" :class="r.selected ? 'border-(--ui-primary) bg-(--ui-bg-elevated)' : 'border-(--ui-border)'">
              <UCheckbox v-model="r.selected" class="mt-2" :aria-label="`${moments.day(r.day, true)} · ${moments.time(`2000-01-01T${r.start}`)}`" />
              <div class="flex min-w-0 flex-1 flex-col gap-1.5">
                <div class="flex flex-wrap gap-2">
                  <UInput v-model="r.day" type="date" :aria-label="$t('scan.day')" class="w-40" />
                  <UInput v-model="r.start" type="time" :aria-label="$t('scan.time')" class="w-28" />
                </div>
                <p v-if="!r.timeRead" class="flex items-center gap-1 text-[12.5px] text-(--fg-mem)"><UIcon name="i-lucide-circle-alert" class="size-3.5" />{{ $t('scan.timeNotRead') }}</p>
                <p v-if="isPast(r.day)" class="flex items-center gap-1 text-[12.5px] text-(--ui-text-muted)"><UIcon name="i-lucide-history" class="size-3.5" />{{ $t('scan.pastNoReminder') }}</p>
              </div>
            </div>
            <UFormField :label="$t('scan.fieldTitle')"><UInput v-model="reviewTitle" class="w-full" /></UFormField>
            <UFormField :label="$t('scan.fieldPlace')"><UInput v-model="reviewPlace" class="w-full" /></UFormField>
            <p class="text-[12.5px] text-(--ui-text-muted)">{{ $t('scan.defaultDuration') }}</p>
          </fieldset>

          <fieldset v-if="items.length">
            <legend class="mb-2 text-sm font-medium text-(--ui-text-highlighted)">{{ destination === 'agenda' ? $t('scan.severalDates') : $t('scan.severalDue') }}</legend>
            <URadioGroup :model-value="item ?? undefined" :items="items.map((label, value) => ({ label, value }))" @update:model-value="(v: unknown) => (item = Number(v))" />
            <p class="mt-1.5 text-[13px] text-(--ui-text-muted)">{{ $t('scan.oneAtATime') }}</p>
          </fieldset>

          <div v-if="canKeep && destination !== 'drive'" class="flex flex-col gap-2 rounded-2xl border border-(--ui-border) p-3">
            <USwitch v-model="keep" :label="$t('scan.keepOriginal')" :description="$t('scan.keepHint')" />
            <div v-if="keep" class="flex flex-wrap items-center gap-2 text-sm">
              <UIcon name="i-lucide-folder" class="size-4 text-(--cloudy-icon)" />
              <span class="min-w-0 flex-1 truncate"><bdi>{{ folder?.name || $t('drive.nav.mine') }}</bdi></span>
              <UButton size="xs" color="neutral" variant="outline" @click="picking = true">{{ $t('scan.changeFolder') }}</UButton>
              <UCheckbox v-if="folder && (destination === 'agenda' || destination === 'tempo')" v-model="remember" :label="$t('scan.rememberFolder', { app: appName(destination) })" class="basis-full" />
            </div>
          </div>
        </template>
      </div>
    </template>
    <template #footer>
      <div class="flex w-full flex-wrap items-center justify-end gap-2">
        <UButton v-if="step !== 'done'" color="neutral" variant="ghost" @click="open = false">{{ $t('common.cancel') }}</UButton>
        <UButton v-if="step === 'pick'" color="neutral" icon="i-lucide-scan-text" :disabled="!ready" @click="read">{{ $t('scan.read') }}</UButton>
        <template v-else-if="step === 'review' && result">
          <UButton v-if="destination === 'drive'" color="neutral" icon="i-lucide-folder-up" :loading="busy" @click="proceed">{{ $t('scan.saveInDrive') }}</UButton>
          <UButton v-else-if="several" color="neutral" icon="i-lucide-calendar-check" :loading="busy" :disabled="!selectedRows.length || !reviewTitle.trim()" @click="saveReviewed">
            {{ $t('scan.saveSelected', { n: selectedRows.length }, selectedRows.length) }}
          </UButton>
          <UButton v-else-if="destination" color="neutral" :icon="found ? 'i-lucide-arrow-right' : 'i-lucide-pencil'" :loading="busy" class="rtl:[&_svg]:rotate-180" :disabled="items.length > 0 && item === null" @click="proceed">
            {{ found ? $t('scan.review', { app: appName(destination) }) : $t('scan.byHand') }}
          </UButton>
        </template>
        <template v-else-if="step === 'done'">
          <UButton v-if="!undone" color="neutral" variant="outline" icon="i-lucide-undo-2" :loading="busy" @click="undo">{{ $t('common.undo') }}</UButton>
          <UButton v-if="reviewLeft.length" color="neutral" variant="outline" icon="i-lucide-pencil" @click="reviewRest">{{ $t('scan.reviewRest') }}</UButton>
          <UButton color="neutral" @click="open = false">{{ $t('common.done') }}</UButton>
        </template>
        <UButton v-else-if="step === 'review' && driveFile" color="neutral" icon="i-lucide-refresh-cw" @click="read">{{ $t('common.retry') }}</UButton>
      </div>
    </template>
  </UModal>
  <DriveMoveDialog v-if="picking" :items="[]" :copy="false" :pick="$t('scan.chooseFolder')" @close="picking = false" @confirm="(id: string, name: string) => { folder = { id, name }; picking = false }" />
</template>
