<script setup lang="ts">
import type { DropdownMenuItem } from '@nuxt/ui'
import type { ScannerSettingsModel } from '~/components/admin/ScannerSettings.vue'
import type { Scanner, ScannerBatch, ScannerDevice, ScannerDuplexSession, ScannerService } from '~/utils/types'

// Administration › Scanners (D-178): network scanners whose document feeder files into an account's Drive.
definePageMeta({ layout: 'app', middleware: 'admin' })
const { t } = useI18n()
useHead({ title: () => t('admin.nav.scanners') })
const api = useApi()
const f = useFormat()
const errorText = useErrorText()
const toast = useToast()
const tasks = useScannerTasks()

const { data, error, needsTwoFactor, reload } = useAdminData(
  async () => await api.get<{ scanners: Scanner[]; worker_online: boolean; service: ScannerService }>('/admin/scanners'),
)
// Usable: turned on by an administrator and the worker answering (it starts with Cloudy, idle until then).
const enabled = computed(() => !!data.value?.service.enabled)
const ready = computed(() => enabled.value && !!data.value?.worker_online)
// Status comes from the worker every few seconds: follow it while the page is open.
let timer: ReturnType<typeof setInterval> | undefined
onMounted(() => {
  timer = setInterval(() => {
    if (document.visibilityState === 'visible' && !busyId.value) reload()
  }, 10_000)
})
onBeforeUnmount(() => clearInterval(timer))

const errors = computed(() => ({
  scanner_worker_offline: t('admin.scanners.workerOffline'),
  scanner_integration_off: t('admin.scanners.service.offTitle'),
  scanner_exists: t('admin.scanners.exists'),
  too_many_scanners: t('admin.scanners.tooMany'),
  validation_error: t('admin.invalid'),
}))

// --- the integration -------------------------------------------------------------------------------------
const switching = ref(false)
const confirmOff = ref(false)
function toggle(v: boolean) {
  if (!v && data.value?.scanners.some((s) => s.state !== 'disabled')) confirmOff.value = true
  else setIntegration(v)
}
async function setIntegration(v: boolean) {
  switching.value = true
  try {
    await api.put('/admin/scanner-integration', { enabled: v })
    confirmOff.value = false
    toast.add({ title: v ? t('admin.scanners.service.turnedOn') : t('admin.scanners.service.turnedOff'), color: 'success' })
    await reload()
  } catch (e) {
    toast.add({ title: errorText(e, errors.value), color: 'error' })
  } finally {
    switching.value = false
  }
}
const health = computed(() => {
  const sv = data.value?.service
  if (!sv) return null
  if (!sv.enabled) return { tone: 'neutral' as const, title: t('admin.scanners.service.offTitle'), text: t('admin.scanners.service.offHelp') }
  if (!sv.worker.online) return { tone: 'warning' as const, title: t('admin.scanners.workerOffline'), text: t('admin.scanners.workerOfflineHelp') }
  if (!sv.ocr.online) return { tone: 'warning' as const, title: t('admin.scanners.service.ocrOffline'), text: t('admin.scanners.service.ocrOfflineHelp') }
  return { tone: 'success' as const, title: t('admin.scanners.service.onTitle'), text: t('admin.scanners.service.onHelp') }
})

// --- setup -------------------------------------------------------------------------------------------------
const setupOpen = ref(false)
const step = ref<'find' | 'settings'>('find')
const findMode = ref<'network' | 'address'>('network')
const network = ref('')
const address = ref('')
const searching = ref(false)
const found = ref<ScannerDevice[] | null>(null)
const findError = ref('')
const device = ref<ScannerDevice | null>(null)
const settings = ref<ScannerSettingsModel>(defaults())
const saving = ref(false)
const formError = ref('')

function defaults(): ScannerSettingsModel {
  return { label: '', account: '', folder: t('admin.scanners.defaultFolder'), resolution: 300, color_mode: 'Grayscale8', languages: ['fra', 'eng'], naming: true, separation: false,
    duplex: false, duplex_order: 'reversed', duplex_rotation: 0, duplex_wait: 120 }
}
function startSetup() {
  step.value = 'find'
  found.value = null
  device.value = null
  findError.value = ''
  formError.value = ''
  settings.value = defaults()
  setupOpen.value = true
}
function taskError(result: Record<string, unknown> | null) {
  const e = String(result?.error || '')
  if (e.includes('not a private')) return t('admin.scanners.notPrivate')
  if (e.includes('small private')) return t('admin.scanners.networkTooLarge')
  return t('admin.scanners.noAnswer')
}
async function find() {
  searching.value = true
  findError.value = ''
  found.value = null
  try {
    if (findMode.value === 'network') {
      const r = await tasks.run('/admin/scanner-tasks/discover', { network: network.value.trim() })
      if (r.state !== 'done') findError.value = taskError(r.result)
      else found.value = ((r.result?.found as ScannerDevice[]) || []).filter((d) => d.feeder)
    } else {
      const r = await tasks.run('/admin/scanner-tasks/probe', { address: address.value.trim() })
      if (r.state !== 'done') findError.value = taskError(r.result)
      else found.value = [r.result as unknown as ScannerDevice]
    }
  } catch (e) {
    findError.value = errorText(e, { ...errors.value, validation_error: t(findMode.value === 'network' ? 'admin.scanners.networkInvalid' : 'admin.scanners.addressInvalid') })
  } finally {
    searching.value = false
  }
}
function choose(d: ScannerDevice) {
  if (!d.feeder) return
  device.value = d
  settings.value = { ...defaults(), label: d.make_model || t('admin.scanners.unnamed') }
  if (d.resolutions.length && !d.resolutions.includes(300)) settings.value.resolution = d.resolutions.find((r) => r >= 200) || d.resolutions[0]!
  step.value = 'settings'
}
const setupReady = computed(() => !!(settings.value.label.trim() && settings.value.account && settings.value.folder.trim() && settings.value.languages.length))
function body(s: ScannerSettingsModel) {
  return {
    label: s.label.trim(),
    account: s.account,
    folder: s.folder.trim(),
    resolution: s.resolution,
    color_mode: s.color_mode,
    ocr_languages: s.languages.join('+'),
    naming: s.naming ? 'account' : 'off',
    separation: s.separation,
    duplex: s.duplex,
    duplex_order: s.duplex_order,
    duplex_rotation: s.duplex_rotation,
    duplex_wait: s.duplex_wait,
  }
}
async function create() {
  if (!device.value) return
  saving.value = true
  formError.value = ''
  try {
    await api.post('/admin/scanners', {
      ...body(settings.value),
      address: device.value.address,
      device_uuid: device.value.uuid,
      make_model: device.value.make_model,
      ...(device.value.tls_sha256 ? { tls_sha256: device.value.tls_sha256 } : {}),
    })
    setupOpen.value = false
    toast.add({ title: t('admin.scanners.created'), description: t('admin.scanners.createdHelp'), color: 'success' })
    reload()
  } catch (e) {
    formError.value = errorText(e, errors.value)
  } finally {
    saving.value = false
  }
}

// --- editing -----------------------------------------------------------------------------------------------
const editing = ref<Scanner | null>(null)
const editSettings = ref<ScannerSettingsModel>(defaults())
const newAddress = ref('')
const verified = ref<ScannerDevice | null>(null)
const verifying = ref(false)
const addressError = ref('')
function startEdit(s: Scanner) {
  editing.value = s
  editSettings.value = {
    label: s.label,
    account: s.account,
    folder: s.folder,
    resolution: s.resolution,
    color_mode: s.color_mode,
    languages: s.ocr_languages.split('+'),
    naming: s.naming !== 'off',
    separation: s.separation,
    duplex: s.duplex,
    duplex_order: s.duplex_order,
    duplex_rotation: s.duplex_rotation,
    duplex_wait: s.duplex_wait,
  }
  newAddress.value = s.address
  verified.value = null
  addressError.value = ''
  formError.value = ''
}
const addressChanged = computed(() => !!editing.value && newAddress.value.trim() !== editing.value.address)
async function verifyAddress() {
  if (!editing.value) return
  verifying.value = true
  addressError.value = ''
  verified.value = null
  try {
    const r = await tasks.run('/admin/scanner-tasks/probe', { address: newAddress.value.trim() })
    const d = r.result as unknown as ScannerDevice
    if (r.state !== 'done') addressError.value = taskError(r.result)
    else if (d.uuid !== editing.value.device_uuid) addressError.value = t('admin.scanners.otherDevice')
    else verified.value = d
  } catch (e) {
    addressError.value = errorText(e, { validation_error: t('admin.scanners.addressInvalid') })
  } finally {
    verifying.value = false
  }
}
async function saveEdit() {
  if (!editing.value) return
  saving.value = true
  formError.value = ''
  try {
    const extra = addressChanged.value && verified.value
      ? { address: verified.value.address, ...(verified.value.tls_sha256 ? { tls_sha256: verified.value.tls_sha256 } : {}) }
      : {}
    await api.patch(`/admin/scanners/${editing.value.id}`, { ...body(editSettings.value), ...extra })
    editing.value = null
    toast.add({ title: t('common.saved'), color: 'success' })
    reload()
  } catch (e) {
    formError.value = errorText(e, errors.value)
  } finally {
    saving.value = false
  }
}

// --- controls ----------------------------------------------------------------------------------------------
const busyId = ref<string | null>(null)
async function act(s: Scanner, action: string, payload: Record<string, unknown> = {}, done?: string) {
  busyId.value = s.id
  try {
    await api.post(`/admin/scanners/${s.id}/${action}`, payload)
    if (done) toast.add({ title: done, color: 'success' })
    await reload()
  } catch (e) {
    toast.add({ title: errorText(e, errors.value), color: 'error' })
  } finally {
    busyId.value = null
  }
}
const testing = ref<string | null>(null)
async function testScan(s: Scanner) {
  testing.value = s.id
  try {
    const r = await tasks.run(`/admin/scanners/${s.id}/test`, {}, 300_000)
    const pages = Number(r.result?.pages || 0)
    if (r.state === 'done' && pages) toast.add({ title: t('admin.scanners.testDone', pages), description: t('admin.scanners.testDoneHelp'), color: 'success' })
    else toast.add({ title: t('admin.scanners.testFailed'), description: t('admin.scanners.testFailedHelp'), color: 'error' })
    reload()
  } catch (e) {
    toast.add({ title: errorText(e, errors.value), color: 'error' })
  } finally {
    testing.value = null
  }
}
// Separator sheets (D-200): the latest feed read for separators, and feeds of separator sheets only, which wait
// until the administrator files them as one document.
function lastBatch(s: Scanner): ScannerBatch | null {
  return s.separation || s.status?.batches?.length ? s.status?.batches?.[0] || null : null
}
function batchText(b: ScannerBatch): string {
  if (b.outcome === 'split' && (b.parts || 0) < 2) return t('admin.scanners.batch.splitOne')
  if (b.outcome === 'split') return t('admin.scanners.batch.split', { pages: b.pages || 0, parts: b.parts || 0 })
  return t(`admin.scanners.batch.${b.outcome}`)
}
function waitingFeeds(s: Scanner): ScannerBatch[] {
  return (s.status?.separators && s.status.batches?.filter((b) => b.outcome === 'separators_only')) || []
}
const filing = ref<string | null>(null)
async function fileWhole(s: Scanner, b: ScannerBatch) {
  filing.value = b.id
  try {
    const r = await tasks.run(`/admin/scanners/${s.id}/feeds/${b.id}/file-whole`, {})
    if (r.state === 'done') toast.add({ title: t('admin.scanners.batch.filed'), color: 'success' })
    else toast.add({ title: t('admin.scanners.batch.notFiled'), color: 'error' })
    reload()
  } catch (e) {
    toast.add({ title: errorText(e, errors.value), color: 'error' })
  } finally {
    filing.value = null
  }
}
// Manual duplex (D-202): the latest session, its decisions when it waits for an administrator, and the
// calibration result, which the administrator may apply to the scanner's settings.
function duplexSession(s: Scanner): ScannerDuplexSession | null {
  const d = s.status?.duplex?.[0]
  if (!d) return null
  // A finished session stays visible for ten minutes; one that needs a decision until it is decided.
  if (['completed', 'filed', 'discarded'].includes(d.state) && Date.now() - new Date(d.at).getTime() > 600_000) return null
  return d
}
function duplexText(d: ScannerDuplexSession): string {
  if (d.state === 'waiting') return t('admin.scanners.duplex.state.waiting', { pages: d.front_pages, seconds: d.remaining ?? 0 })
  if (d.state === 'recovery') return t(`admin.scanners.duplex.reason.${d.reason || 'held'}`)
  if (d.state === 'completed' && d.cal_ok != null) return t('admin.scanners.duplex.state.calibrated')
  if (d.state === 'completed') return t('admin.scanners.duplex.state.completed', { pages: 2 * d.front_pages })
  return t(`admin.scanners.duplex.state.${d.state}`)
}
function calibrationDiffers(s: Scanner, d: ScannerDuplexSession): boolean {
  return !!d.cal_ok && (d.cal_order !== s.duplex_order || d.cal_rotation !== s.duplex_rotation)
}
const deciding = ref<string | null>(null)
const discarding = ref<{ s: Scanner; d: ScannerDuplexSession } | null>(null)
async function decide(s: Scanner, d: ScannerDuplexSession, action: 'file' | 'merge' | 'discard') {
  deciding.value = `${d.id}:${action}`
  try {
    const r = await tasks.run(`/admin/scanners/${s.id}/duplex/${d.id}/${action}`, {})
    if (r.state === 'done') toast.add({ title: t(`admin.scanners.duplex.done.${action}`), color: 'success' })
    else toast.add({ title: t('admin.scanners.duplex.notDone'), color: 'error' })
    discarding.value = null
    reload()
  } catch (e) {
    toast.add({ title: errorText(e, errors.value), color: 'error' })
  } finally {
    deciding.value = null
  }
}
async function applyCalibration(s: Scanner, d: ScannerDuplexSession) {
  busyId.value = s.id
  try {
    await api.patch(`/admin/scanners/${s.id}`, { duplex_order: d.cal_order, duplex_rotation: d.cal_rotation })
    toast.add({ title: t('admin.scanners.duplex.applied'), color: 'success' })
    reload()
  } catch (e) {
    toast.add({ title: errorText(e, errors.value), color: 'error' })
  } finally {
    busyId.value = null
  }
}
const removing = ref<Scanner | null>(null)
async function remove() {
  if (!removing.value) return
  const s = removing.value
  busyId.value = s.id
  try {
    await api.del(`/admin/scanners/${s.id}`)
    removing.value = null
    toast.add({ title: t('admin.scanners.removed'), color: 'success' })
    reload()
  } catch (e) {
    toast.add({ title: errorText(e), color: 'error' })
  } finally {
    busyId.value = null
  }
}
function menu(s: Scanner): DropdownMenuItem[][] {
  const pause: DropdownMenuItem[] =
    s.state === 'active'
      ? [
          { label: t('admin.scanners.pauseHour'), icon: 'i-lucide-pause', onSelect: () => act(s, 'pause', { minutes: 60 }, t('admin.scanners.paused')) },
          { label: t('admin.scanners.pauseDay'), icon: 'i-lucide-pause', onSelect: () => act(s, 'pause', { minutes: 1440 }, t('admin.scanners.paused')) },
          { label: t('admin.scanners.pauseOn'), icon: 'i-lucide-circle-pause', onSelect: () => act(s, 'pause', {}, t('admin.scanners.paused')) },
        ]
      : []
  return [
    [{ label: t('admin.scanners.edit'), icon: 'i-lucide-settings-2', onSelect: () => startEdit(s) }, ...pause],
    [
      s.state === 'disabled'
        ? { label: t('admin.scanners.enable'), icon: 'i-lucide-power', onSelect: () => act(s, 'enable', {}, t('admin.scanners.enabled')) }
        : { label: t('admin.scanners.disable'), icon: 'i-lucide-power-off', onSelect: () => act(s, 'disable', {}, t('admin.scanners.disabled')) },
      { label: t('admin.scanners.renew'), icon: 'i-lucide-key-round', onSelect: () => act(s, 'credential', {}, t('admin.scanners.renewed')) },
    ],
    [{ label: t('admin.scanners.remove'), icon: 'i-lucide-trash-2', color: 'error', onSelect: () => (removing.value = s) }],
  ]
}

// --- status ------------------------------------------------------------------------------------------------
type Tone = 'success' | 'warning' | 'error' | 'neutral' | 'info'
function condition(s: Scanner): { tone: Tone; text: string } {
  const st = s.status
  if (!enabled.value) return { tone: 'neutral', text: t('admin.scanners.state.integrationOff') }
  if (s.state === 'disabled') return { tone: 'neutral', text: t('admin.scanners.state.disabled') }
  if (!data.value?.worker_online || !s.worker_online || !st) return { tone: 'neutral', text: t('admin.scanners.state.unknown') }
  if (st.identity?.startsWith('mismatch') || st.identity?.startsWith('refused')) return { tone: 'error', text: t('admin.scanners.state.identity') }
  if (st.scanner === 'unreachable') return { tone: 'error', text: t('admin.scanners.state.unreachable') }
  if (st.hold) return { tone: 'error', text: t('admin.scanners.state.hold') }
  if (st.duplex_recovery) return { tone: 'warning', text: t('admin.scanners.duplex.state.recovery') }
  const session = st.duplex?.[0]
  if (session?.state === 'scanning_back') return { tone: 'info', text: t('admin.scanners.duplex.state.scanning_back') }
  if (session?.state === 'waiting') return { tone: 'info', text: t('admin.scanners.duplex.state.waitingShort') }
  if (st.scanning) return { tone: 'info', text: t('admin.scanners.state.scanning') }
  if (s.state === 'paused') return { tone: 'warning', text: s.paused_until ? t('admin.scanners.state.pausedUntil', { when: f.relative(s.paused_until) }) : t('admin.scanners.state.paused') }
  if (st.scanner && st.scanner !== 'Idle') return { tone: 'warning', text: t('admin.scanners.state.busy') }
  return { tone: 'success', text: st.armed ? t('admin.scanners.state.ready') : t('admin.scanners.state.waitEmpty') }
}
function feeder(s: Scanner) {
  const v = s.status?.feeder
  if (v === 'ScannerAdfLoaded') return t('admin.scanners.feeder.loaded')
  if (v === 'ScannerAdfEmpty') return t('admin.scanners.feeder.empty')
  return t('admin.scanners.feeder.unknown')
}
</script>

<template>
  <AdminFrame :error="error" :needs-two-factor="needsTwoFactor">
    <template #toolbar>
      <h1>{{ $t('admin.nav.scanners') }}</h1>
      <UButton class="ms-auto" icon="i-lucide-plus" :disabled="!ready" @click="startSetup">{{ $t('admin.scanners.add') }}</UButton>
    </template>

    <div v-if="!data" class="space-y-2"><USkeleton v-for="i in 2" :key="i" class="h-28" /></div>
    <template v-else>
      <!-- The integration: the administrator's switch and the health of the scanner and OCR services. -->
      <section class="mb-4 rounded-xl bg-(--ui-bg) p-5 ring-1 ring-(--ui-border)" :aria-label="$t('admin.scanners.service.title')">
        <div class="flex flex-wrap items-center gap-4">
          <span
            class="grid size-12 shrink-0 place-items-center rounded-xl"
            :class="{
              'bg-(--ui-success)/10 text-(--ui-success)': health?.tone === 'success',
              'bg-(--ui-warning)/10 text-(--ui-warning)': health?.tone === 'warning',
              'bg-(--ui-bg-elevated) text-(--ui-text-muted)': health?.tone === 'neutral',
            }"
          >
            <UIcon :name="health?.tone === 'warning' ? 'i-lucide-plug-zap' : 'i-lucide-scan-line'" class="size-6" />
          </span>
          <div class="min-w-56 flex-1" role="status">
            <p class="font-semibold text-(--ui-text-highlighted)">{{ health?.title }}</p>
            <p class="text-sm text-(--ui-text-muted)">{{ health?.text }}</p>
          </div>
          <USwitch
            :model-value="enabled"
            :label="$t('admin.scanners.service.switch')"
            :loading="switching"
            :disabled="switching"
            @update:model-value="(v: boolean) => toggle(v)"
          />
        </div>
        <dl class="mt-4 grid gap-x-6 gap-y-1 border-t border-(--ui-border) pt-3 text-sm sm:grid-cols-[auto_1fr_auto_1fr]">
          <dt class="text-(--ui-text-muted)">{{ $t('admin.scanners.service.worker') }}</dt>
          <dd class="flex items-center gap-1.5">
            <span class="size-2 rounded-full" :class="data.service.worker.online ? 'bg-(--ui-success)' : 'bg-(--ui-text-dimmed)'" aria-hidden="true" />
            {{ data.service.worker.online ? $t('admin.scanners.service.running') : $t('admin.scanners.service.notRunning') }}
            <span v-if="data.service.worker.version" class="text-(--ui-text-dimmed)">· <bdi dir="ltr">{{ data.service.worker.version }}</bdi></span>
          </dd>
          <dt class="text-(--ui-text-muted)">{{ $t('admin.scanners.service.ocr') }}</dt>
          <dd class="flex items-center gap-1.5">
            <span class="size-2 rounded-full" :class="data.service.ocr.online ? 'bg-(--ui-success)' : 'bg-(--ui-text-dimmed)'" aria-hidden="true" />
            {{ data.service.ocr.online ? $t('admin.scanners.service.running') : $t('admin.scanners.service.notRunning') }}
          </dd>
          <dt class="text-(--ui-text-muted)">{{ $t('admin.scanners.service.lastContact') }}</dt>
          <dd>{{ data.service.worker.seen_at ? f.relative(data.service.worker.seen_at) : $t('admin.scanners.never') }}</dd>
          <template v-if="data.service.changed_at">
            <dt class="text-(--ui-text-muted)">{{ $t('admin.scanners.service.changed') }}</dt>
            <dd class="min-w-0 [overflow-wrap:anywhere]">{{ f.relative(data.service.changed_at) }} · <bdi>{{ data.service.changed_by }}</bdi></dd>
          </template>
        </dl>
      </section>
      <div v-if="!data.scanners.length" class="rounded-xl py-16 text-center ring-1 ring-(--ui-border)">
        <UIcon name="i-lucide-scan-line" class="size-8 text-(--ui-text-dimmed)" />
        <p class="mt-2 font-medium text-(--ui-text-highlighted)">{{ $t('admin.scanners.none') }}</p>
        <p class="mx-auto mt-1 max-w-md text-sm text-(--ui-text-muted)">{{ $t('admin.scanners.noneHelp') }}</p>
        <p v-if="!enabled" class="mx-auto mt-1 max-w-md text-sm text-(--ui-text-muted)">{{ $t('admin.scanners.service.turnOnFirst') }}</p>
      </div>
      <ul v-else class="grid gap-3 lg:grid-cols-2">
        <li v-for="s in data.scanners" :key="s.id" class="min-w-0 rounded-xl bg-(--ui-bg) p-4 ring-1 ring-(--ui-border)">
          <div class="flex items-start gap-3">
            <UIcon name="i-lucide-printer" class="mt-0.5 size-5 shrink-0 text-(--ui-text-muted)" />
            <div class="min-w-0 flex-1">
              <h2 class="truncate font-medium text-(--ui-text-highlighted)">{{ s.label }}</h2>
              <p class="truncate text-xs text-(--ui-text-muted)"><bdi>{{ s.make_model }}</bdi> · <bdi dir="ltr">{{ s.address }}</bdi></p>
            </div>
            <UBadge :color="condition(s).tone" variant="subtle" size="sm" class="shrink-0">{{ condition(s).text }}</UBadge>
            <UDropdownMenu :items="menu(s)" :content="{ align: 'end' }">
              <UButton color="neutral" variant="ghost" size="sm" icon="i-lucide-ellipsis-vertical" :loading="busyId === s.id" :aria-label="$t('admin.scanners.actions', { name: s.label })" />
            </UDropdownMenu>
          </div>
          <dl class="mt-3 grid grid-cols-[auto_1fr] gap-x-4 gap-y-1 text-sm">
            <dt class="text-(--ui-text-muted)">{{ $t('admin.scanners.destination') }}</dt>
            <dd class="min-w-0 [overflow-wrap:anywhere]"><bdi>{{ s.account }}</bdi> · {{ $t('drive.nav.mine') }} / <bdi>{{ s.folder }}</bdi></dd>
            <dt class="text-(--ui-text-muted)">{{ $t('admin.scanners.quality') }}</dt>
            <dd>
              {{ $t(`admin.scanners.dpi.${s.resolution}`) }} · {{ $t(`admin.scanners.color.${s.color_mode}`) }} ·
              {{ s.ocr_languages.split('+').map((l) => $t(`admin.scanners.lang.${l}`)).join(', ') }}
            </dd>
            <template v-if="s.status">
              <dt class="text-(--ui-text-muted)">{{ $t('admin.scanners.feederLabel') }}</dt>
              <dd>{{ feeder(s) }}</dd>
              <dt class="text-(--ui-text-muted)">{{ $t('admin.scanners.lastScan') }}</dt>
              <dd>
                {{ s.status.last_scan_at ? f.relative(s.status.last_scan_at) : $t('admin.scanners.never') }}
                <template v-if="s.status.pending"> · {{ $t('admin.scanners.pending', s.status.pending) }}</template>
              </dd>
              <template v-if="s.status.hold || s.status.incomplete">
                <dt class="text-(--ui-text-muted)">{{ $t('admin.scanners.kept') }}</dt>
                <dd class="text-(--ui-error)">{{ $t('admin.scanners.keptBody', { hold: s.status.hold || 0, incomplete: s.status.incomplete || 0 }) }}</dd>
              </template>
              <template v-if="s.duplex || duplexSession(s)">
                <dt class="text-(--ui-text-muted)">{{ $t('admin.scanners.duplex.short') }}</dt>
                <dd data-testid="scanner-duplex-state">
                  <template v-if="duplexSession(s)">{{ duplexText(duplexSession(s)!) }}</template>
                  <template v-else>{{ $t('admin.scanners.duplex.ready') }}</template>
                  <span v-if="s.status.adf_duplex != null" class="block text-xs text-(--ui-text-dimmed)">
                    {{ $t(s.status.adf_duplex ? 'admin.scanners.duplex.nativeYes' : 'admin.scanners.duplex.nativeNo') }}
                  </span>
                </dd>
              </template>
              <template v-if="lastBatch(s)">
                <dt class="text-(--ui-text-muted)">{{ $t('admin.scanners.separationLabel') }}</dt>
                <dd data-testid="scanner-batch">
                  {{ batchText(lastBatch(s)!) }}
                  <span v-if="lastBatch(s)!.at" class="text-(--ui-text-dimmed)">· {{ f.relative(lastBatch(s)!.at!) }}</span>
                </dd>
              </template>
            </template>
          </dl>
          <div v-for="b in waitingFeeds(s)" :key="b.id" class="mt-2 flex flex-wrap items-center gap-2 rounded-lg bg-(--ui-bg-elevated) px-3 py-2 text-sm">
            <UIcon name="i-lucide-files" class="size-4 shrink-0 text-(--ui-text-muted)" />
            <span class="min-w-0 flex-1">{{ $t('admin.scanners.batch.waiting') }}</span>
            <UButton size="xs" color="neutral" variant="outline" :loading="filing === b.id" :disabled="!ready" @click="fileWhole(s, b)">
              {{ $t('admin.scanners.batch.fileWhole') }}
            </UButton>
          </div>
          <template v-for="d in [duplexSession(s)]" :key="d?.id || 'none'">
            <div
              v-if="d && (d.state === 'recovery' || d.state === 'waiting')"
              class="mt-2 rounded-lg px-3 py-2 text-sm"
              :class="d.state === 'recovery' ? 'bg-(--ui-warning)/10 ring-1 ring-(--ui-warning)/40' : 'bg-(--ui-bg-elevated)'"
              data-testid="duplex-decision"
            >
              <p class="flex items-start gap-2">
                <UIcon :name="d.state === 'recovery' ? 'i-lucide-triangle-alert' : 'i-lucide-hourglass'" class="mt-0.5 size-4 shrink-0" />
                <span class="min-w-0 flex-1">
                  {{ d.state === 'recovery' ? $t('admin.scanners.duplex.keptBody', { front: d.front_pages, back: d.back_pages ?? 0 }) : $t('admin.scanners.duplex.waitingBody') }}
                </span>
              </p>
              <div class="mt-2 flex flex-wrap gap-2">
                <UButton size="xs" color="neutral" variant="outline" icon="i-lucide-files" :loading="deciding === `${d.id}:file`" :disabled="!ready || !!deciding" @click="decide(s, d, 'file')">
                  {{ $t(d.back_pages ? 'admin.scanners.duplex.fileBoth' : 'admin.scanners.duplex.fileFront') }}
                </UButton>
                <UButton v-if="d.mergeable" size="xs" color="neutral" variant="outline" icon="i-lucide-combine" :loading="deciding === `${d.id}:merge`" :disabled="!ready || !!deciding" @click="decide(s, d, 'merge')">
                  {{ $t('admin.scanners.duplex.merge') }}
                </UButton>
                <UButton size="xs" color="error" variant="ghost" icon="i-lucide-trash-2" :disabled="!ready || !!deciding" @click="discarding = { s, d }">
                  {{ $t('admin.scanners.duplex.discard') }}
                </UButton>
              </div>
            </div>
            <div v-else-if="d && d.cal_ok != null" class="mt-2 flex flex-wrap items-center gap-2 rounded-lg bg-(--ui-bg-elevated) px-3 py-2 text-sm" data-testid="duplex-calibration-result">
              <UIcon :name="d.cal_ok ? 'i-lucide-ruler' : 'i-lucide-circle-x'" class="size-4 shrink-0 text-(--ui-text-muted)" />
              <span class="min-w-0 flex-1">
                <template v-if="!d.cal_ok">{{ $t('admin.scanners.duplex.calibrationFailed') }}</template>
                <template v-else>
                  {{ $t('admin.scanners.duplex.calibrationResult', { order: $t(`admin.scanners.duplex.order.${d.cal_order}`), rotation: $t(`admin.scanners.duplex.rotation.${d.cal_rotation}`) }) }}
                  <template v-if="!calibrationDiffers(s, d)"> {{ $t('admin.scanners.duplex.calibrationMatches') }}</template>
                </template>
              </span>
              <UButton v-if="calibrationDiffers(s, d)" size="xs" :loading="busyId === s.id" @click="applyCalibration(s, d)">{{ $t('admin.scanners.duplex.apply') }}</UButton>
            </div>
          </template>
          <p v-if="s.status?.last_error" class="mt-2 line-clamp-2 text-xs text-(--ui-text-muted)">
            <UIcon name="i-lucide-info" class="me-1 inline size-3.5 align-[-2px]" />{{ $t('admin.scanners.lastError') }} <bdi dir="ltr">{{ s.status.last_error }}</bdi>
          </p>
          <div class="mt-3 flex flex-wrap gap-2">
            <UButton
              v-if="s.state === 'paused'"
              size="sm"
              icon="i-lucide-play"
              :loading="busyId === s.id"
              @click="act(s, 'resume', {}, $t('admin.scanners.resumed'))"
            >
              {{ $t('admin.scanners.resume') }}
            </UButton>
            <UButton
              size="sm"
              color="neutral"
              variant="outline"
              icon="i-lucide-file-scan"
              :loading="testing === s.id"
              :disabled="s.state === 'disabled' || !ready"
              @click="testScan(s)"
            >
              {{ $t('admin.scanners.test') }}
            </UButton>
          </div>
        </li>
      </ul>
      <p class="mt-4 text-xs text-(--ui-text-muted)">{{ $t('admin.scanners.howItWorks') }}</p>
    </template>

    <!-- Setup: find the scanner, then its destination and quality. -->
    <UModal v-model:open="setupOpen" :title="$t('admin.scanners.add')" :description="step === 'find' ? $t('admin.scanners.findHelp') : $t('admin.scanners.settingsHelp')" :ui="{ content: 'sm:max-w-2xl' }">
      <template #body>
        <div v-if="step === 'find'" class="space-y-4">
          <UTabs
            v-model="findMode"
            :items="[{ label: $t('admin.scanners.searchNetwork'), value: 'network' }, { label: $t('admin.scanners.byAddress'), value: 'address' }]"
            :content="false"
            size="sm"
          />
          <form class="flex items-end gap-2" @submit.prevent="find">
            <UFormField v-if="findMode === 'network'" class="flex-1" :label="$t('admin.scanners.network')" :help="$t('admin.scanners.networkHelp')">
              <UInput v-model="network" dir="ltr" class="w-full" placeholder="192.168.1.0/24" />
            </UFormField>
            <UFormField v-else class="flex-1" :label="$t('admin.scanners.address')" :help="$t('admin.scanners.addressHelp')">
              <UInput v-model="address" dir="ltr" class="w-full" placeholder="http://192.168.1.20" />
            </UFormField>
            <UButton type="submit" icon="i-lucide-search" :loading="searching" :disabled="!(findMode === 'network' ? network.trim() : address.trim())" class="mb-6">
              {{ findMode === 'network' ? $t('admin.scanners.search') : $t('admin.scanners.check') }}
            </UButton>
          </form>
          <p v-if="searching" class="text-sm text-(--ui-text-muted)" role="status">{{ $t('admin.scanners.searching') }}</p>
          <UAlert v-if="findError" color="error" variant="subtle" :title="findError" />
          <template v-if="found">
            <p v-if="!found.length" class="text-sm text-(--ui-text-muted)">{{ $t('admin.scanners.nothingFound') }}</p>
            <ul v-else class="divide-y divide-(--ui-border) rounded-lg ring-1 ring-(--ui-border)">
              <li v-for="d in found" :key="d.uuid" class="flex items-center gap-3 px-3 py-2 text-sm">
                <UIcon name="i-lucide-printer" class="size-4 text-(--ui-text-muted)" />
                <div class="min-w-0 flex-1">
                  <p class="truncate font-medium">{{ d.make_model || $t('admin.scanners.unnamed') }}</p>
                  <p class="truncate text-xs text-(--ui-text-muted)">
                    <bdi dir="ltr">{{ d.address }}</bdi> ·
                    {{ d.feeder ? $t('admin.scanners.hasFeeder') : $t('admin.scanners.noFeeder') }}
                    <template v-if="data?.scanners.some((s) => s.device_uuid === d.uuid)"> · {{ $t('admin.scanners.alreadySetUp') }}</template>
                  </p>
                </div>
                <UButton size="sm" :disabled="!d.feeder || data?.scanners.some((s) => s.device_uuid === d.uuid)" @click="choose(d)">{{ $t('admin.scanners.choose') }}</UButton>
              </li>
            </ul>
          </template>
        </div>
        <form v-else id="scanner-setup" class="space-y-4" @submit.prevent="create">
          <div class="flex items-center gap-2 rounded-lg bg-(--ui-bg-elevated) px-3 py-2 text-sm">
            <UIcon name="i-lucide-printer" class="size-4 text-(--ui-text-muted)" />
            <span class="min-w-0 flex-1 truncate">{{ device?.make_model }} · <bdi dir="ltr">{{ device?.address }}</bdi></span>
            <UButton size="xs" color="neutral" variant="ghost" @click="step = 'find'">{{ $t('admin.scanners.change') }}</UButton>
          </div>
          <UAlert v-if="formError" color="error" variant="subtle" :title="formError" />
          <AdminScannerSettings v-model="settings" :resolutions="device?.resolutions" :color-modes="device?.color_modes" />
        </form>
      </template>
      <template #footer>
        <div class="flex w-full justify-end gap-2">
          <UButton color="neutral" variant="ghost" @click="setupOpen = false">{{ $t('common.cancel') }}</UButton>
          <UButton v-if="step === 'settings'" type="submit" form="scanner-setup" :loading="saving" :disabled="!setupReady">{{ $t('admin.scanners.addConfirm') }}</UButton>
        </div>
      </template>
    </UModal>

    <!-- Settings of a scanner that is set up. -->
    <UModal :open="!!editing" :title="$t('admin.scanners.edit')" :description="editing?.label" :ui="{ content: 'sm:max-w-2xl' }" @update:open="(v) => !v && (editing = null)">
      <template #body>
        <form id="scanner-edit" class="space-y-4" @submit.prevent="saveEdit">
          <UAlert v-if="formError" color="error" variant="subtle" :title="formError" />
          <UFormField :label="$t('admin.scanners.address')" :help="$t('admin.scanners.addressChangeHelp')" :error="addressError || undefined">
            <div class="flex gap-2">
              <UInput v-model="newAddress" dir="ltr" class="w-full" @update:model-value="verified = null" />
              <UButton v-if="addressChanged" color="neutral" variant="outline" :loading="verifying" @click="verifyAddress">{{ $t('admin.scanners.check') }}</UButton>
            </div>
          </UFormField>
          <p v-if="verified" class="-mt-2 text-xs text-(--ui-success)"><UIcon name="i-lucide-circle-check" class="me-1 inline size-3.5 align-[-2px]" />{{ $t('admin.scanners.sameDevice') }}</p>
          <AdminScannerSettings v-model="editSettings" />
        </form>
      </template>
      <template #footer>
        <div class="flex w-full justify-end gap-2">
          <UButton color="neutral" variant="ghost" @click="editing = null">{{ $t('common.cancel') }}</UButton>
          <UButton type="submit" form="scanner-edit" :loading="saving" :disabled="(addressChanged && !verified) || !editSettings.label.trim() || !editSettings.languages.length">
            {{ $t('common.save') }}
          </UButton>
        </div>
      </template>
    </UModal>

    <UModal :open="confirmOff" :title="$t('admin.scanners.service.offConfirmTitle')" :description="$t('admin.scanners.service.offConfirmBody')" @update:open="(v) => !v && (confirmOff = false)">
      <template #footer>
        <div class="flex w-full justify-end gap-2">
          <UButton color="neutral" variant="ghost" @click="confirmOff = false">{{ $t('common.cancel') }}</UButton>
          <UButton color="warning" :loading="switching" @click="setIntegration(false)">{{ $t('admin.scanners.service.offConfirm') }}</UButton>
        </div>
      </template>
    </UModal>

    <UModal
      :open="!!discarding"
      :title="$t('admin.scanners.duplex.discardTitle')"
      :description="$t('admin.scanners.duplex.discardBody', { pages: (discarding?.d.front_pages || 0) + (discarding?.d.back_pages || 0) })"
      @update:open="(v) => !v && (discarding = null)"
    >
      <template #footer>
        <div class="flex w-full justify-end gap-2">
          <UButton color="neutral" variant="ghost" @click="discarding = null">{{ $t('common.cancel') }}</UButton>
          <UButton color="error" :loading="!!deciding" @click="discarding && decide(discarding.s, discarding.d, 'discard')">{{ $t('admin.scanners.duplex.discard') }}</UButton>
        </div>
      </template>
    </UModal>
    <UModal :open="!!removing" :title="$t('admin.scanners.removeTitle', { name: removing?.label })" :description="$t('admin.scanners.removeBody')" @update:open="(v) => !v && (removing = null)">
      <template #footer>
        <div class="flex w-full justify-end gap-2">
          <UButton color="neutral" variant="ghost" @click="removing = null">{{ $t('common.cancel') }}</UButton>
          <UButton color="error" :loading="!!busyId" @click="remove">{{ $t('admin.scanners.remove') }}</UButton>
        </div>
      </template>
    </UModal>
  </AdminFrame>
</template>
