<script setup lang="ts">
import type { NavItem, TempoItem } from '~/utils/types'
import { parseTempo } from '~/utils/quickentry'
import type { TempoDraft } from '~/utils/quickentry'
import type { ScanHandoff, TempoScanPrefill } from '~/utils/scanprefill'

// Tempo (D-190, design 09 "Tempo sur ordinateur", 08 iPhone): reminders and due dates, late first, then the
// next 7 days, then later; the selected one opens beside the list (in a sheet on phones). Done and paid are
// records: the next date follows, Undo reopens it, snoozing moves only this occurrence. ?filter= and
// ?item=<id> (from notifications) are in the address. Smart Scan (D-192) fills the sheet from a scanned bill or
// letter; drafts (saved before they were complete) come first.
definePageMeta({ layout: 'app' })
type Filter = 'all' | 'late' | 'week' | 'repeating' | 'done'
const { t, locale } = useI18n()
const api = useApi()
const toast = useToast()
const errorText = useErrorText()
const route = useRoute()
const router = useRouter()
const moments = useMoments()
const f = useFormat()
const phone = useMediaQuery('(max-width: 1279px)')
useHead({ title: () => t('apps.tempo.name') })

const filter = computed<Filter>(() => (['late', 'week', 'repeating', 'done'].includes(route.query.filter as string) ? (route.query.filter as Filter) : 'all'))
const items = ref<TempoItem[] | null>(null)
async function load() {
  try {
    items.value = (await api.get<{ items: TempoItem[] }>('/tempo/items?drafts=1')).items
  } catch (e) {
    items.value ??= []
    toast.add({ title: errorText(e), color: 'error' })
  }
}
onMounted(load)
useAppEvent('tempo_changed', () => {
  load()
  if (selected.value) loadDetail(selected.value.id)
})

const drafts = computed(() => (items.value || []).filter((i) => i.draft))
const open = computed(() => (items.value || []).filter((i) => !i.finished && !i.draft))
const late = computed(() => open.value.filter((i) => (i.days_left ?? 0) < 0))
const week = computed(() => open.value.filter((i) => i.days_left !== null && i.days_left >= 0 && i.days_left <= 7))
const later = computed(() => open.value.filter((i) => (i.days_left ?? 0) > 7))
const counts = computed(() => ({
  all: open.value.length,
  late: late.value.length,
  week: week.value.length,
  repeating: open.value.filter((i) => i.repeat).length,
  done: (items.value || []).filter((i) => i.finished || i.last).length,
}))
const sections = computed(() => {
  if (filter.value === 'late') return [{ key: 'late', items: late.value }]
  if (filter.value === 'week') return [{ key: 'week', items: week.value }]
  if (filter.value === 'repeating') return [{ key: 'repeating', items: open.value.filter((i) => i.repeat) }]
  if (filter.value === 'done') {
    const done = (items.value || []).filter((i) => i.finished || i.last).sort((a, b) => (b.last?.at || '').localeCompare(a.last?.at || ''))
    return [{ key: 'done', items: done }]
  }
  return [{ key: 'drafts', items: drafts.value }, { key: 'late', items: late.value }, { key: 'week', items: week.value }, { key: 'later', items: later.value }].filter((s) => s.items.length)
})
const subtitle = computed(() =>
  [late.value.length ? t('tempo.lateCount', { count: late.value.length }, late.value.length) : '', week.value.length ? t('tempo.weekCount', { count: week.value.length }, week.value.length) : '']
    .filter(Boolean)
    .join(' · ') || t('tempo.allClear'),
)

function badge(i: TempoItem): { text: string; cls: string } {
  if (i.draft) return { text: t('scan.draft'), cls: 'bg-(--tint-mem) text-(--fg-mem)' }
  if (i.finished || i.days_left === null) return { text: t('tempo.finished'), cls: 'bg-(--ui-bg-elevated) text-(--ui-text-muted)' }
  const d = i.days_left
  if (d < 0) return { text: t('tempo.late', { n: -d }, -d), cls: 'bg-(--tint-err) text-(--fg-err)' }
  if (d <= 1) return { text: moments.daysFrom(d), cls: 'bg-(--app-tint) text-(--app-on-tint)' }
  if (d <= 7) return { text: t('tempo.inDays', { n: d }, d), cls: 'bg-(--app-tint) text-(--app-on-tint)' }
  return { text: moments.day(i.due!), cls: 'bg-(--ui-bg-elevated) text-(--ui-text)' }
}
function repeatText(i: { repeat: { freq: string; interval: number } | null }) {
  const r = i.repeat
  if (!r) return t('tempo.once')
  return r.interval === 1 ? t(`tempo.every1.${r.freq}`) : t(`tempo.everyN.${r.freq}`, { n: r.interval })
}
const money = (i: TempoItem) => (i.amount !== null ? moments.money(i.amount, i.currency || '') : '')
const line = (i: TempoItem) => [repeatText(i), money(i)].filter(Boolean).join(' · ')

// --- selection and detail ------------------------------------------------------------------------------------
const selected = ref<TempoItem | null>(null)
const detailOpen = ref(false)
async function loadDetail(id: string) {
  try {
    selected.value = await api.get<TempoItem>(`/tempo/items/${id}`)
  } catch {
    selected.value = null
  }
}
async function select(id: string) {
  await loadDetail(id)
  if (!selected.value) {
    toast.add({ title: t('tempo.gone'), icon: 'i-lucide-circle-help' })
    return
  }
  if (phone.value) detailOpen.value = true
}
onMounted(() => route.query.item && select(route.query.item as string))
watch(() => route.query.item, (id) => id && select(id as string))
watch(detailOpen, (v) => !v && route.query.item && router.replace({ query: { ...route.query, item: undefined } }))
const canEdit = computed(() => selected.value?.role === 'owner' || selected.value?.role === 'editor')

const busy = ref(false)
const ringing = ref<string | null>(null)
async function act(path: string, body: unknown) {
  busy.value = true
  try {
    const res = await api.post<TempoItem>(`/tempo/items/${selected.value!.id}/${path}`, body)
    selected.value = res
    load()
    return res
  } catch (e) {
    toast.add({ title: errorText(e), color: 'error' })
    return null
  } finally {
    busy.value = false
  }
}
async function complete(i: TempoItem) {
  if (!i.occurrence) return
  if (selected.value?.id !== i.id) await loadDetail(i.id)
  const occurrence = i.occurrence
  const status = i.amount !== null ? 'paid' : 'done'
  ringing.value = i.id
  setTimeout(() => (ringing.value = null), 700)
  const res = await act('complete', { occurrence, status })
  if (!res) return
  toast.add({
    title: status === 'paid' ? t('tempo.markedPaid', { title: i.title }) : t('tempo.markedDone', { title: i.title }),
    description: res.occurrence ? t('tempo.nextOn', { date: moments.day(res.occurrence, true) }) : undefined,
    icon: 'i-lucide-circle-check',
    actions: [{ label: t('common.undo'), onClick: () => { selected.value = res; act('reopen', { occurrence }) } }],
  })
}
function snooze(days: number) {
  const i = selected.value!
  const base = moments.parseDay(isoDay(new Date()))
  const until = isoDay(new Date(base.getFullYear(), base.getMonth(), base.getDate() + days))
  act('snooze', { occurrence: i.occurrence, until }).then((r) => r && toast.add({ title: t('tempo.snoozed', { date: moments.day(until, true) }), icon: 'i-lucide-alarm-clock' }))
}
async function remove() {
  const i = selected.value!
  try {
    await api.del(`/tempo/items/${i.id}`)
    selected.value = null
    detailOpen.value = false
    await load()
    const restore = i.role === 'owner'
      ? async () => {
          // Undo: the same id brings it back with its history (D-190).
          await api.post('/tempo/items', { id: i.id, title: i.title, notes: i.notes, due: i.occurrence || i.anchor, repeat: i.repeat, amount: i.amount, currency: i.currency, remind_days: i.remind_days, remind_time: i.remind_time, time_zone: i.time_zone, document: i.document?.id ?? null, ...(i.draft ? { draft: true } : {}) }).catch((e) => toast.add({ title: errorText(e), color: 'error' }))
          load()
        }
      : null
    toast.add({ title: i.role === 'owner' ? t('tempo.deleted', { title: i.title }) : t('tempo.left', { title: i.title }), icon: 'i-lucide-trash-2', actions: restore ? [{ label: t('common.undo'), onClick: restore }] : [] })
  } catch (e) {
    toast.add({ title: errorText(e), color: 'error' })
  }
}

// --- quick entry -----------------------------------------------------------------------------------------------
const entry = ref('')
const shake = ref(false)
const preview = computed<TempoDraft | null>(() => (entry.value.trim() ? parseTempo(entry.value, { now: new Date(), lang: locale.value }) : null))
const sheet = ref(false)
const editing = ref<TempoItem | null>(null)
const draft = ref<TempoDraft | null>(null)
const scanned = ref<TempoScanPrefill | null>(null)
const scanning = ref(false)
const smartScan = useSmartScan()
function reviewScan(h: ScanHandoff) {
  if (h.app !== 'tempo') return
  draft.value = null
  editing.value = null
  scanned.value = h.prefill
  sheet.value = true
}
onMounted(() => {
  // A scan started on Home or in Drive continues here.
  const h = smartScan.handoff.value
  if (h?.app === 'tempo') {
    smartScan.handoff.value = null
    reviewScan(h)
  }
})
function newItem() {
  draft.value = null
  editing.value = null
  scanned.value = null
  sheet.value = true
}
function submit() {
  const d = preview.value
  if (!d) {
    shake.value = true
    setTimeout(() => (shake.value = false), 400)
    return
  }
  if (!d.title) d.title = entry.value.trim()
  // Without a date, or with a repetition and no date, the sheet asks.
  draft.value = d.due ? d : { ...d, due: d.repeat ? isoDay(new Date()) : null }
  editing.value = null
  scanned.value = null
  sheet.value = true
}
function saved(i: TempoItem, created: boolean) {
  if (created && !scanned.value) entry.value = ''
  if (i.draft) toast.add({ title: t('scan.draftSaved'), description: t('scan.draftSavedHint'), icon: 'i-lucide-file-pen-line' })
  scanned.value = null
  selected.value = i
  load()
}
const sharing = ref(false)

const nav = computed<NavItem[]>(() => {
  const n = (v: number) => (v ? f.number(v) : undefined)
  return [
    { label: t('tempo.filters.all'), icon: 'i-lucide-list', to: '/tempo', current: filter.value === 'all', badge: n(counts.value.all), section: t('tempo.filters.title') },
    { label: t('tempo.filters.late'), icon: 'i-lucide-clock-alert', to: '/tempo?filter=late', current: filter.value === 'late', badge: n(counts.value.late), alert: counts.value.late > 0 },
    { label: t('tempo.filters.week'), icon: 'i-lucide-calendar-range', to: '/tempo?filter=week', current: filter.value === 'week', badge: n(counts.value.week) },
    { label: t('tempo.filters.repeating'), icon: 'i-lucide-repeat', to: '/tempo?filter=repeating', current: filter.value === 'repeating', badge: n(counts.value.repeating) },
    { label: t('tempo.filters.done'), icon: 'i-lucide-check', to: '/tempo?filter=done', current: filter.value === 'done', badge: n(counts.value.done) },
  ]
})
const tabs = computed<NavItem[]>(() => nav.value.slice(0, 4).map((x) => ({ ...x, section: undefined, badge: undefined })))
</script>

<template>
  <AppGate app="tempo">
    <AppFrame :title="$t('apps.tempo.name')" :items="nav" :tabs="tabs">
      <template #actions>
        <UButton icon="i-lucide-scan-text" color="neutral" variant="outline" @click="scanning = true">{{ $t('scan.button') }}</UButton>
        <UButton icon="i-lucide-plus" color="neutral" @click="newItem">{{ $t('tempo.new') }}</UButton>
      </template>
      <template #toolbar>
        <div class="min-w-0 flex-1">
          <h1>{{ filter === 'all' ? $t('tempo.title') : $t(`tempo.filters.${filter}`) }}</h1>
          <p>{{ subtitle }}</p>
        </div>
      </template>

      <div class="grid gap-6" :class="items && !items.length && !selected ? '' : 'xl:grid-cols-[minmax(0,1fr)_380px]'">
        <div class="flex min-w-0 flex-col gap-4">
          <form class="flex flex-col gap-2" @submit.prevent="submit">
            <UInput
              v-model="entry"
              size="xl"
              icon="i-lucide-plus"
              class="w-full"
              :class="shake ? 'mi-shake' : ''"
              :placeholder="$t('tempo.placeholder')"
              :aria-label="$t('tempo.quickLabel')"
              :ui="{ base: 'rounded-[14px] bg-(--ui-bg) shadow-sm' }"
              autocomplete="off"
              enterkeyhint="go"
            />
            <p v-if="preview && (preview.due || preview.repeat || preview.amount !== null)" class="flex flex-wrap items-center gap-1.5 text-[13px] text-(--ui-text-muted)" aria-live="polite">
              <span v-if="preview.due" class="rounded-full bg-(--app-tint) px-2.5 py-0.5 font-medium text-(--app-on-tint)">{{ moments.day(preview.due) }}</span>
              <span v-if="preview.repeat" class="rounded-full bg-(--app-tint) px-2.5 py-0.5 font-medium text-(--app-on-tint)">{{ repeatText(preview) }}</span>
              <span v-if="preview.amount !== null" class="rounded-full bg-(--app-tint) px-2.5 py-0.5 font-medium text-(--app-on-tint)">{{ moments.money(preview.amount, preview.currency || '') }}</span>
              <span v-if="preview.remindDays" class="rounded-full bg-(--app-tint) px-2.5 py-0.5 font-medium text-(--app-on-tint)">{{ $t('tempo.remindDaysBefore', { n: preview.remindDays[0] }, preview.remindDays[0]!) }}</span>
            </p>
          </form>

          <div v-if="!items" class="flex flex-col gap-2" role="status" :aria-label="$t('common.loading')">
            <div v-for="n in 5" :key="n" class="sk h-16 rounded-2xl bg-(--ui-bg-elevated)" />
          </div>
          <AppEmptyState v-else-if="!items.length || (filter === 'all' && !sections.some((s) => s.items.length))" app="tempo" :title="$t('tempo.emptyTitle')" :body="$t('tempo.emptyBody')" />
          <div v-else-if="!sections.some((s) => s.items.length)" class="flex flex-col items-center gap-3 py-12 text-center">
            <UIcon name="i-lucide-list-filter" class="size-10 text-(--ui-text-dimmed)" />
            <h2 class="font-title text-xl font-semibold text-(--ui-text-highlighted)">{{ $t('tempo.emptyFilter') }}</h2>
          </div>
          <section v-for="s in sections" :key="s.key" :aria-labelledby="`tempo-${s.key}`">
            <h2 :id="`tempo-${s.key}`" class="mb-2 flex items-center gap-2 text-[12px] font-semibold uppercase tracking-[0.06em] text-(--ui-text-muted)">
              <span class="size-1.5 rounded-full" :class="s.key === 'late' ? 'bg-(--cloudy-late)' : s.key === 'drafts' ? 'bg-(--fg-mem)' : 'bg-(--ui-border-accented)'" aria-hidden="true" />
              {{ s.key === 'drafts' ? $t('scan.drafts') : $t(`tempo.sections.${s.key}`) }} · {{ s.items.length }}
            </h2>
            <ul class="flex flex-col gap-2">
              <li v-for="i in s.items" :key="i.id">
                <div
                  class="flex min-h-16 items-center gap-2 rounded-2xl border bg-(--ui-bg) pe-3 transition-colors"
                  :class="selected?.id === i.id ? 'border-(--app-accent) ring-2 ring-(--app-tint)' : 'border-(--ui-border)'"
                >
                  <button
                    v-if="!i.finished && i.occurrence && i.role !== 'viewer'"
                    type="button"
                    class="flex size-12 shrink-0 items-center justify-center rounded-full"
                    :aria-label="i.amount !== null ? $t('tempo.markPaidOf', { title: i.title }) : $t('tempo.markDoneOf', { title: i.title })"
                    @click="complete(i)"
                  >
                    <span v-if="ringing === i.id" class="mi-cb flex size-6 items-center justify-center rounded-full bg-(--app-accent) text-white"><UIcon name="i-lucide-check" class="size-4" /></span>
                    <span v-else class="size-6 rounded-full border-2" :class="(i.days_left ?? 0) < 0 ? 'border-(--cloudy-late)' : 'border-(--ui-border-accented)'" />
                  </button>
                  <span v-else class="flex size-12 shrink-0 items-center justify-center text-(--ui-text-muted)"><UIcon :name="i.draft ? 'i-lucide-file-pen-line' : i.finished ? 'i-lucide-circle-check' : 'i-lucide-circle'" class="size-6" :class="i.draft ? 'text-(--fg-mem)' : ''" /></span>
                  <button type="button" class="flex min-w-0 flex-1 items-center gap-3 py-2 text-start" @click="select(i.id)">
                    <span class="min-w-0 flex-1">
                      <span class="block truncate font-medium text-(--ui-text-highlighted)">{{ i.title || $t('scan.untitled') }}</span>
                      <span class="flex items-center gap-1 truncate text-[13px] text-(--ui-text-muted)"><UIcon v-if="i.repeat" name="i-lucide-repeat" class="size-3.5 shrink-0" />{{ filter === 'done' && i.last ? $t(`tempo.lastStatus.${i.last.status}`, { date: moments.day(i.last.occurrence) }) : line(i) }}</span>
                    </span>
                    <span class="shrink-0 rounded-full px-2.5 py-0.5 text-[12.5px] font-semibold" :class="badge(i).cls">{{ badge(i).text }}</span>
                    <span v-if="i.people.length" class="flex -space-x-1.5 rtl:space-x-reverse max-sm:hidden"><CollabAvatar v-for="p in [i.owner, ...i.people]" :key="p?.id" :person="p" size="xs" /></span>
                  </button>
                </div>
              </li>
            </ul>
          </section>
        </div>

        <!-- Detail: beside the list on wide screens, a sheet below 1280 px. -->
        <aside v-if="!phone && selected" class="self-start xl:sticky xl:top-[calc(var(--cloudy-topbar)+24px)]" :aria-label="selected.title">
          <TempoDetail :item="selected" :can-edit="canEdit" :busy="busy" @complete="complete(selected)" @snooze="snooze" @edit="editing = selected; draft = null; scanned = null; sheet = true" @share="sharing = true" @remove="remove" @reopen="(o: string) => act('reopen', { occurrence: o })" />
        </aside>
      </div>

      <template #fab>
        <div class="flex flex-col items-center gap-3">
          <UButton icon="i-lucide-scan-text" size="lg" color="neutral" variant="outline" class="rounded-full bg-(--ui-bg) shadow-lg" :aria-label="$t('scan.button')" @click="scanning = true" />
          <UButton icon="i-lucide-plus" size="xl" color="neutral" class="rounded-full shadow-lg" :aria-label="$t('tempo.new')" @click="newItem" />
        </div>
      </template>
    </AppFrame>

    <USlideover v-if="phone" v-model:open="detailOpen" :title="selected?.title || $t('apps.tempo.name')" side="bottom" :ui="{ header: 'sr-only' }">
      <template #body>
        <TempoDetail v-if="selected" :item="selected" :can-edit="canEdit" :busy="busy" flat @complete="complete(selected)" @snooze="snooze" @edit="editing = selected; draft = null; scanned = null; sheet = true" @share="sharing = true" @remove="remove" @reopen="(o: string) => act('reopen', { occurrence: o })" />
      </template>
    </USlideover>
    <TempoItemSheet v-model:open="sheet" :item="editing" :draft="draft" :scan="scanned" @saved="saved" />
    <ScanDialog v-model:open="scanning" source="tempo" @review="reviewScan" />
    <CollabShareModal
      v-if="selected"
      v-model:open="sharing"
      app="tempo"
      :base="`/tempo/items/${selected.id}`"
      :title="selected.title"
      :owner="selected.owner"
      :members="selected.people"
      :role="selected.role"
      @changed="loadDetail(selected.id); load()"
      @left="selected = null; detailOpen = false; load()"
    />
  </AppGate>
</template>
