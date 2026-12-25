<script setup lang="ts">
import type { AgendaEvent, NavItem, Person } from '~/utils/types'
import { parseAgenda } from '~/utils/quickentry'
import type { AgendaDraft } from '~/utils/quickentry'
import type { AgendaScanPrefill, ScanHandoff } from '~/utils/scanprefill'
import { intlLocale } from '~~/i18n/plurals'

// Agenda (D-190, design 09 "Agenda sur ordinateur", 07 iPhone): upcoming, day, week and month views, the
// quick entry at the top ("Dentiste jeudi 10h pour Noah"), people as filters. Appointments are shown in this
// device's time; one created in another zone says so in its sheet. The view and day are in the address
// (?view=week&date=2026-12-21), and notifications open ?event=<id>. Smart Scan (D-192) fills the sheet from a
// scanned card or letter; drafts (saved before they were complete) wait above the upcoming list.
definePageMeta({ layout: 'app' })
type View = 'upcoming' | 'day' | 'week' | 'month'
const { t, locale } = useI18n()
const { say } = useWords()
const api = useApi()
const toast = useToast()
const errorText = useErrorText()
const route = useRoute()
const router = useRouter()
const moments = useMoments()
const { session } = useSession()
useHead({ title: () => t('apps.agenda.name') })

const view = computed<View>(() => (['upcoming', 'day', 'week', 'month'].includes(route.query.view as string) ? (route.query.view as View) : 'upcoming'))
const anchor = computed(() => (/^\d{4}-\d{2}-\d{2}$/.test(String(route.query.date || '')) ? moments.parseDay(String(route.query.date)) : startOfDay(new Date())))
function go(q: Record<string, string | undefined>) {
  router.replace({ query: { ...route.query, ...q } })
}
function startOfDay(d: Date) {
  return new Date(d.getFullYear(), d.getMonth(), d.getDate())
}
const addDays = (d: Date, n: number) => new Date(d.getFullYear(), d.getMonth(), d.getDate() + n)
const firstDay = computed(() => {
  try {
    const info = (new Intl.Locale(intlLocale(locale.value)) as Intl.Locale & { weekInfo?: { firstDay: number }; getWeekInfo?: () => { firstDay: number } })
    return (info.getWeekInfo?.() ?? info.weekInfo)?.firstDay ?? 1
  } catch {
    return 1
  }
})
const weekStart = (d: Date) => addDays(d, -((d.getDay() - (firstDay.value % 7) + 7) % 7))
const range = computed<[Date, Date]>(() => {
  const a = anchor.value
  if (view.value === 'day') return [a, addDays(a, 1)]
  if (view.value === 'week') return [weekStart(a), addDays(weekStart(a), 7)]
  const first = new Date(a.getFullYear(), a.getMonth(), 1)
  const start = weekStart(first)
  return [start, addDays(start, 42)]
})
const days = computed(() => {
  const [s, e] = range.value
  const out: Date[] = []
  for (let d = s; d < e; d = addDays(d, 1)) out.push(d)
  return out
})

const events = ref<AgendaEvent[] | null>(null)
const people = ref<Person[]>([])
let req = 0
async function load() {
  const n = ++req
  try {
    const res = view.value === 'upcoming'
      ? await api.get<{ events: AgendaEvent[] }>('/agenda/upcoming?limit=100')
      : await api.get<{ events: AgendaEvent[] }>(`/agenda/events?from=${encodeURIComponent(range.value[0].toISOString())}&to=${encodeURIComponent(range.value[1].toISOString())}`)
    if (n === req) events.value = res.events
  } catch (e) {
    if (n === req) events.value ??= []
    toast.add({ title: errorText(e), color: 'error' })
  }
}
const drafts = ref<AgendaEvent[]>([])
async function loadDrafts() {
  drafts.value = (await api.get<{ events: AgendaEvent[] }>('/agenda/drafts').catch(() => ({ events: [] }))).events
}
// The accounts that can use Agenda: read again each time the form opens, so an account created or granted since
// appears without signing in again (acceptance finding of 2026-12-20). The form keeps what was typed meanwhile.
async function loadPeople() {
  const res = await api.get<{ people: Person[] }>('/agenda/people').catch(() => null)
  if (res) people.value = res.people
}
let firstPeople: Promise<void> | null = null
const smartScan = useSmartScan()
onMounted(async () => {
  load()
  loadDrafts()
  await (firstPeople = loadPeople())
  const id = route.query.event as string | undefined
  if (id) openEvent(id)
  // A scan started on Home or in Drive continues here.
  const h = smartScan.handoff.value
  if (h?.app === 'agenda') {
    smartScan.handoff.value = null
    reviewScan(h)
  }
})
watch(() => [view.value, range.value[0].getTime()], load)
watch(() => route.query.event, (id) => id && openEvent(id as string))
function follow() {
  load()
  loadDrafts()
}
useAppEvent('agenda_changed', follow)
useCatchUp(follow)

// People filters (design: a colour per person in the left column).
const hidden = ref<Set<string>>(new Set())
const me = computed(() => session.value?.user.id)
function concerns(e: AgendaEvent) {
  return [e.owner?.id, ...e.people.map((p) => p.id)].filter(Boolean) as string[]
}
const shown = computed(() => (events.value || []).filter((e) => concerns(e).some((id) => !hidden.value.has(id))))
function toggleFilter(id: string) {
  const s = new Set(hidden.value)
  if (s.has(id)) s.delete(id)
  else s.add(id)
  hidden.value = s
}

// Instants shown in this device's time; all-day appointments by their dates.
const local = (iso: string) => new Date(iso)
function onDay(e: AgendaEvent, d: Date) {
  if (e.all_day) return e.start_date! <= isoDay(d) && isoDay(d) <= e.end_date!
  return local(e.start_at) < addDays(d, 1) && local(e.end_at) > d
}
const timeFmt = computed(() => new Intl.DateTimeFormat(intlLocale(locale.value), { hour: 'numeric', minute: '2-digit' }))
// The hour axis: "8 AM" or "08" as the language writes hours.
const hourFmt = computed(() => new Intl.DateTimeFormat(intlLocale(locale.value), { hour: 'numeric' }))
const hm = (iso: string) => timeFmt.value.format(local(iso))
const isToday = (d: Date) => isoDay(d) === isoDay(new Date())

// Week and day grids: 48 px per hour; overlapping appointments share the column side by side.
const HOUR = 48
function placed(d: Date) {
  const list = shown.value
    .filter((e) => !e.all_day && onDay(e, d))
    .map((e) => {
      const s = Math.max(0, (local(e.start_at).getTime() - d.getTime()) / 60000)
      const end = Math.min(1440, (local(e.end_at).getTime() - d.getTime()) / 60000)
      return { e, s, end: Math.max(end, s + 20), col: 0, cols: 1 }
    })
    .sort((a, b) => a.s - b.s || b.end - a.end)
  let group: typeof list = []
  let groupEnd = -1
  const flush = () => {
    const cols = Math.max(1, ...group.map((g) => g.col + 1))
    for (const g of group) g.cols = cols
    group = []
  }
  for (const item of list) {
    if (item.s >= groupEnd) {
      flush()
      groupEnd = -1
    }
    const used = new Set(group.filter((g) => g.end > item.s).map((g) => g.col))
    let c = 0
    while (used.has(c)) c++
    item.col = c
    group.push(item)
    groupEnd = Math.max(groupEnd, item.end)
  }
  flush()
  return list
}
const grid = ref<HTMLElement | null>(null)
watch([grid, view], () => nextTick(() => grid.value && (grid.value.scrollTop = 7 * HOUR)), { immediate: true })
const nowMinutes = ref(0)
const tick = () => (nowMinutes.value = new Date().getHours() * 60 + new Date().getMinutes())
let clock: ReturnType<typeof setInterval> | undefined
onMounted(() => {
  tick()
  clock = setInterval(tick, 60_000)
})
onBeforeUnmount(() => clearInterval(clock))

// Upcoming: grouped by day, the next one highlighted (design "Prochain").
const upcomingGroups = computed(() => {
  const out: { day: string; items: AgendaEvent[] }[] = []
  for (const e of shown.value) {
    const day = e.all_day ? (e.start_date! < isoDay(new Date()) ? isoDay(new Date()) : e.start_date!) : isoDay(local(e.start_at) < new Date() ? new Date() : local(e.start_at))
    const last = out[out.length - 1]
    if (last?.day === day) last.items.push(e)
    else out.push({ day, items: [e] })
  }
  return out
})
const next = computed(() => shown.value.find((e) => !e.all_day && local(e.end_at) > new Date()) ?? null)
const dayLabel = (day: string) => {
  const diff = Math.round((moments.parseDay(day).getTime() - startOfDay(new Date()).getTime()) / 86400000)
  return diff >= 0 && diff <= 1 ? `${moments.daysFrom(diff)} · ${moments.day(day)}` : moments.day(day, true)
}

const title = computed(() => {
  const [s, e] = range.value
  const fmt = new Intl.DateTimeFormat(intlLocale(locale.value), { day: 'numeric', month: 'long', year: 'numeric' })
  if (view.value === 'upcoming') return t('agenda.upcoming')
  if (view.value === 'day') return moments.day(isoDay(s), true)
  if (view.value === 'week') return fmt.formatRange(s, addDays(e, -1))
  return moments.month(anchor.value.getFullYear(), anchor.value.getMonth())
})
function step(n: number) {
  const a = anchor.value
  const d = view.value === 'day' ? addDays(a, n) : view.value === 'week' ? addDays(a, 7 * n) : new Date(a.getFullYear(), a.getMonth() + n, 1)
  go({ date: isoDay(d) })
}

// --- quick entry and sheet -------------------------------------------------------------------------------------
const entry = ref('')
const shake = ref(false)
const sheet = ref(false)
watch(sheet, (v) => v && loadPeople())
const current = ref<AgendaEvent | null>(null)
const draft = ref<(AgendaDraft & { alt: string | null }) | null>(null)
const scanned = ref<AgendaScanPrefill | null>(null)
const scanning = ref(false)
function reviewScan(h: ScanHandoff) {
  if (h.app !== 'agenda') return
  draft.value = null
  current.value = null
  scanned.value = h.prefill
  sheet.value = true
}
function swapped(day: string) {
  const [y, m, d] = day.split('-').map(Number)
  let v = new Date(y!, d! - 1, m!)
  if (v.getMonth() !== d! - 1) return null
  if (v < startOfDay(new Date())) v = new Date(y! + 1, d! - 1, m!)
  return isoDay(v)
}
async function submit() {
  const text = entry.value.trim()
  if (!text) {
    shake.value = true
    setTimeout(() => (shake.value = false), 400)
    return
  }
  if (!people.value.length) await firstPeople // a sentence sent at once still finds the person it names
  const d = parseAgenda(text, { now: new Date(), lang: locale.value, people: people.value.filter((p) => !p.me) })
  if (!d.title) d.title = text
  draft.value = { ...d, alt: d.ambiguous.includes('order') && d.date ? swapped(d.date) : null }
  current.value = null
  scanned.value = null
  sheet.value = true
}
function newOn(day?: Date, hour?: number) {
  draft.value = day ? { title: '', date: isoDay(day), time: hour !== undefined ? `${String(hour).padStart(2, '0')}:00` : null, location: null, people: [], ambiguous: [], alt: null } : null
  current.value = null
  scanned.value = null
  sheet.value = true
}
async function openEvent(id: string) {
  const e = events.value?.find((x) => x.id === id) ?? drafts.value.find((x) => x.id === id) ?? (await api.get<AgendaEvent>(`/agenda/events/${id}`).catch(() => null))
  if (!e) {
    toast.add({ title: t('agenda.gone'), icon: 'i-lucide-calendar-x' })
    go({ event: undefined })
    return
  }
  draft.value = null
  scanned.value = null
  current.value = e
  sheet.value = true
}
watch(sheet, (v) => !v && route.query.event && go({ event: undefined }))
const stamped = ref<string | null>(null)
function saved(e: AgendaEvent, created: boolean) {
  if (e.draft) toast.add({ title: t('scan.draftSaved'), description: t('scan.draftSavedHint'), icon: 'i-lucide-file-pen-line' })
  else if (created || scanned.value) {
    if (created) entry.value = ''
    stamped.value = e.id
    toast.add({ title: t('agenda.saved', { title: say(e, 'title'), when: e.all_day ? moments.day(e.start_date!) : moments.instant(e.start_at) }), icon: 'i-lucide-calendar-check' })
  }
  scanned.value = null
  loadDrafts()
  load()
}
function deleted(e: AgendaEvent) {
  events.value = (events.value || []).filter((x) => x.id !== e.id)
  const restore = e.role === 'owner'
    ? async () => {
        // Undo: the same id brings it back as it was (D-190).
        const when = e.all_day ? { start_date: e.start_date, end_date: e.end_date } : { start_local: e.start_local, end_local: e.end_local }
        const body = { id: e.id, title: e.title, location: e.location, notes: e.notes, all_day: e.all_day, time_zone: e.time_zone, reminders: e.reminders, document: e.document?.id ?? null, ...(e.draft ? { draft: true } : { people: e.people.map((p) => ({ id: p.id, role: p.role })) }), ...Object.fromEntries(Object.entries(when).filter(([, v]) => v)) }
        await api.post('/agenda/events', body).catch((err) => toast.add({ title: errorText(err), color: 'error' }))
        load()
        loadDrafts()
      }
    : null
  toast.add({ title: e.role === 'owner' ? t('agenda.deleted', { title: say(e, 'title') }) : t('agenda.removed', { title: say(e, 'title') }), icon: 'i-lucide-trash-2', actions: restore ? [{ label: t('common.undo'), onClick: restore }] : [] })
}

const nav = computed<NavItem[]>(() => [
  { label: t('agenda.upcoming'), icon: 'i-lucide-list', to: '/agenda?view=upcoming', current: view.value === 'upcoming', section: t('agenda.views') },
  { label: t('agenda.dayView'), icon: 'i-lucide-calendar-1', to: '/agenda?view=day', current: view.value === 'day' },
  { label: t('agenda.weekView'), icon: 'i-lucide-calendar-range', to: '/agenda?view=week', current: view.value === 'week' },
  { label: t('agenda.monthView'), icon: 'i-lucide-calendar-days', to: '/agenda?view=month', current: view.value === 'month' },
])
const tabs = computed<NavItem[]>(() => nav.value.map((n) => ({ ...n, section: undefined })))
const filterPeople = computed(() => [...people.value].sort((a, b) => Number(!!b.me) - Number(!!a.me)))
const weekdayNames = computed(() => days.value.slice(0, 7).map((d) => moments.weekdayShort(d)))
</script>

<template>
  <AppGate app="agenda">
    <AppFrame :title="$t('apps.agenda.name')" :items="nav" :tabs="tabs">
      <template v-if="filterPeople.length > 1" #sidebar>
        <div class="flex flex-col gap-0.5">
          <p class="px-3.5 pb-1.5 text-[11.5px] font-semibold uppercase tracking-[0.08em] text-(--ui-text-dimmed)">{{ $t('agenda.peopleFilter') }}</p>
          <label v-for="p in filterPeople" :key="p.id" class="flex min-h-11 cursor-pointer items-center gap-3 rounded-control px-3.5 text-[15px] hover:bg-(--ui-bg-elevated)">
            <UCheckbox :model-value="!hidden.has(p.id)" :aria-label="p.me ? $t('agenda.me') : p.name" @update:model-value="toggleFilter(p.id)" />
            <CollabAvatar :person="p" size="xs" />
            <span class="truncate">{{ p.me ? $t('agenda.me') : p.name.split(' ')[0] }}</span>
          </label>
        </div>
      </template>
      <template #actions>
        <template v-if="view !== 'upcoming'">
          <UButton icon="i-lucide-chevron-left" color="neutral" variant="ghost" class="rtl:rotate-180" :aria-label="$t('agenda.previous')" @click="step(-1)" />
          <UButton icon="i-lucide-chevron-right" color="neutral" variant="ghost" class="rtl:rotate-180" :aria-label="$t('agenda.next')" @click="step(1)" />
          <UButton color="neutral" variant="outline" @click="go({ date: undefined })">{{ $t('agenda.today') }}</UButton>
        </template>
        <UButton icon="i-lucide-scan-text" color="neutral" variant="outline" @click="scanning = true">{{ $t('scan.button') }}</UButton>
        <UButton icon="i-lucide-plus" color="neutral" @click="newOn()">{{ $t('agenda.new') }}</UButton>
      </template>
      <template #toolbar>
        <h1 class="min-w-0 flex-1 truncate">{{ title }}</h1>
        <div v-if="view !== 'upcoming'" class="flex items-center gap-1 sm:hidden">
          <UButton icon="i-lucide-chevron-left" color="neutral" variant="ghost" class="rtl:rotate-180" :aria-label="$t('agenda.previous')" @click="step(-1)" />
          <UButton color="neutral" variant="outline" size="sm" @click="go({ date: undefined })">{{ $t('agenda.today') }}</UButton>
          <UButton icon="i-lucide-chevron-right" color="neutral" variant="ghost" class="rtl:rotate-180" :aria-label="$t('agenda.next')" @click="step(1)" />
        </div>
      </template>

      <form class="mb-5" @submit.prevent="submit">
        <UInput
          v-model="entry"
          size="xl"
          icon="i-lucide-plus"
          class="w-full"
          :class="shake ? 'mi-shake' : ''"
          :placeholder="$t('agenda.placeholder')"
          :aria-label="$t('agenda.quickLabel')"
          :ui="{ base: 'rounded-[14px] bg-(--ui-bg) shadow-sm' }"
          autocomplete="off"
          enterkeyhint="go"
        />
      </form>

      <section v-if="events && view === 'upcoming' && drafts.length" class="mb-5 max-w-3xl" aria-labelledby="agenda-drafts">
        <h2 id="agenda-drafts" class="mb-2 flex items-center gap-2 text-[12px] font-semibold uppercase tracking-[0.06em] text-(--fg-mem)">{{ $t('scan.drafts') }} · {{ drafts.length }}</h2>
        <ul class="overflow-hidden rounded-2xl border border-dashed border-(--ui-border-accented) bg-(--ui-bg)">
          <li v-for="e in drafts" :key="e.id" class="border-b border-(--ui-border) last:border-b-0">
            <button type="button" class="flex min-h-14 w-full items-center gap-3 px-4 py-2 text-start hover:bg-(--ui-bg-elevated)" @click="openEvent(e.id)">
              <UIcon name="i-lucide-file-pen-line" class="size-5 shrink-0 text-(--fg-mem)" />
              <span class="min-w-0 flex-1">
                <span class="block truncate font-medium text-(--ui-text-highlighted)">{{ say(e, 'title') || $t('scan.untitled') }}</span>
                <span class="block truncate text-[13px] text-(--ui-text-muted)">{{ e.start_date ? moments.day(e.start_date, true) : e.start_at ? moments.instant(e.start_at) : $t('scan.noDateYet') }}<template v-if="e.location"> · {{ e.location }}</template></span>
              </span>
              <UIcon v-if="e.document" name="i-lucide-paperclip" class="size-4 shrink-0 text-(--ui-text-muted)" :aria-label="$t('scan.hasDocument')" />
              <UIcon name="i-lucide-chevron-right" class="size-4 shrink-0 text-(--ui-text-dimmed) rtl:rotate-180" />
            </button>
          </li>
        </ul>
      </section>
      <div v-if="!events" class="flex flex-col gap-2" role="status" :aria-label="$t('common.loading')">
        <div v-for="n in 4" :key="n" class="sk h-16 rounded-2xl bg-(--ui-bg-elevated)" />
      </div>

      <!-- Upcoming -->
      <AppEmptyState v-else-if="view === 'upcoming' && !upcomingGroups.length && !next && !drafts.length" app="agenda" :title="$t('agenda.emptyTitle')" :body="$t('agenda.emptyBody')" />
      <section v-else-if="view === 'upcoming'" class="flex max-w-3xl flex-col gap-5">
        <button
          v-if="next"
          type="button"
          class="flex items-center gap-4 rounded-2xl bg-(--app-tint) p-4 text-start text-(--app-on-tint)"
          @click="openEvent(next.id)"
        >
          <span class="flex flex-col"><span class="text-[12px] font-semibold uppercase tracking-[0.06em]">{{ $t('agenda.nextUp') }}</span>
            <span class="font-title text-xl font-semibold">{{ say(next, 'title') }}</span>
            <span class="text-sm">{{ moments.instant(next.start_at) }}<template v-if="next.location"> · {{ next.location }}</template></span></span>
          <span class="ms-auto flex -space-x-1.5 rtl:space-x-reverse"><CollabAvatar v-for="p in [next.owner, ...next.people]" :key="p?.id" :person="p" /></span>
        </button>
        <section v-for="g in upcomingGroups" :key="g.day" :aria-label="dayLabel(g.day)">
          <h2 class="mb-2 text-[12px] font-semibold uppercase tracking-[0.06em] text-(--ui-text-muted)">{{ dayLabel(g.day) }}</h2>
          <ul class="overflow-hidden rounded-2xl border border-(--ui-border) bg-(--ui-bg)">
            <li v-for="e in g.items" :key="e.id" class="border-b border-(--ui-border) last:border-b-0">
              <button type="button" class="flex min-h-16 w-full items-center gap-4 px-4 py-2 text-start hover:bg-(--ui-bg-elevated)" :class="stamped === e.id ? 'mi-rise' : ''" @click="openEvent(e.id)">
                <span class="w-14 shrink-0 text-sm font-semibold tabular-nums text-(--ui-text-highlighted)">{{ e.all_day ? $t('agenda.allDayShort') : hm(e.start_at) }}</span>
                <span class="min-w-0 flex-1">
                  <span class="block truncate font-medium text-(--ui-text-highlighted)">{{ say(e, 'title') }}</span>
                  <span v-if="e.location || !e.all_day" class="block truncate text-[13px] text-(--ui-text-muted)">
                    <template v-if="!e.all_day">{{ hm(e.start_at) }}–{{ hm(e.end_at) }}</template><template v-if="e.location"> · {{ e.location }}</template>
                  </span>
                </span>
                <span class="flex -space-x-1.5 rtl:space-x-reverse"><CollabAvatar v-for="p in e.people.length || e.admin_view ? [e.owner, ...e.people] : []" :key="p?.id" :person="p" size="xs" /></span>
              </button>
            </li>
          </ul>
        </section>
      </section>

      <!-- Day and week: hours on the side, one column per day. -->
      <section v-else-if="view === 'day' || view === 'week'" class="overflow-hidden rounded-2xl border border-(--ui-border) bg-(--ui-bg)">
        <div class="grid border-b border-(--ui-border)" :style="{ gridTemplateColumns: `56px repeat(${days.length}, minmax(0, 1fr))` }">
          <span />
          <div v-for="d in days" :key="d.getTime()" class="flex flex-col items-center gap-1 py-2 text-[13px]">
            <span class="text-(--ui-text-muted)">{{ moments.weekdayShort(d) }}</span>
            <span class="flex size-7 items-center justify-center rounded-full font-semibold tabular-nums" :class="isToday(d) ? 'bg-(--app-accent) text-(--ui-bg)' : 'text-(--ui-text-highlighted)'">{{ d.getDate() }}</span>
            <button
              v-for="e in shown.filter((x) => x.all_day && onDay(x, d))"
              :key="e.id"
              type="button"
              class="w-[calc(100%-8px)] truncate rounded-md bg-(--app-tint) px-1.5 py-0.5 text-start text-[12px] font-medium text-(--app-on-tint)"
              @click="openEvent(e.id)"
            >{{ say(e, 'title') }}</button>
          </div>
        </div>
        <div ref="grid" class="relative max-h-[calc(100dvh-300px)] min-h-[420px] overflow-y-auto">
          <div class="relative grid" :style="{ gridTemplateColumns: `56px repeat(${days.length}, minmax(0, 1fr))`, height: `${24 * HOUR}px` }">
            <div class="relative">
              <span v-for="h in 23" :key="h" class="absolute end-2 -translate-y-1/2 whitespace-nowrap text-[11.5px] tabular-nums text-(--ui-text-dimmed)" :style="{ top: `${h * HOUR}px` }">{{ hourFmt.format(new Date(2000, 0, 1, h)) }}</span>
            </div>
            <div
              v-for="d in days"
              :key="d.getTime()"
              class="relative border-s border-(--ui-border)"
              :class="isToday(d) ? 'bg-(--app-tint)/30' : ''"
            >
              <button
                v-for="h in 24"
                :key="h"
                type="button"
                class="absolute inset-x-0 border-t border-(--ui-border)/60 hover:bg-(--ui-bg-elevated)/60"
                :style="{ top: `${(h - 1) * HOUR}px`, height: `${HOUR}px` }"
                :aria-label="$t('agenda.newAt', { when: `${moments.day(isoDay(d))} ${timeFmt.format(new Date(2000, 0, 1, h - 1))}` })"
                tabindex="-1"
                @click="newOn(d, h - 1)"
              />
              <span v-if="isToday(d)" class="pointer-events-none absolute inset-x-0 z-10 h-0.5 bg-(--app-accent)" :style="{ top: `${(nowMinutes / 60) * HOUR}px` }" aria-hidden="true" />
              <button
                v-for="p in placed(d)"
                :key="p.e.id"
                type="button"
                class="absolute z-[5] overflow-hidden rounded-lg border-s-[3px] border-(--app-accent) bg-(--app-tint) px-1.5 py-1 text-start text-[12px] leading-tight text-(--app-on-tint) shadow-sm"
                :class="stamped === p.e.id ? 'mi-stamp' : ''"
                :style="{ top: `${(p.s / 60) * HOUR}px`, height: `${Math.max(22, ((p.end - p.s) / 60) * HOUR - 2)}px`, insetInlineStart: `calc(${(p.col / p.cols) * 100}% + 2px)`, width: `calc(${100 / p.cols}% - 4px)` }"
                @click="openEvent(p.e.id)"
              >
                <span class="block truncate font-semibold">{{ say(p.e, 'title') }}</span>
                <span class="block truncate">{{ hm(p.e.start_at) }}<template v-if="p.e.location"> · {{ p.e.location }}</template></span>
              </button>
            </div>
          </div>
        </div>
      </section>

      <!-- Month -->
      <section v-else class="overflow-hidden rounded-2xl border border-(--ui-border) bg-(--ui-bg)">
        <div class="grid grid-cols-7 border-b border-(--ui-border)">
          <span v-for="(w, n) in weekdayNames" :key="n" class="py-2 text-center text-[12px] font-semibold uppercase tracking-[0.04em] text-(--ui-text-muted)">{{ w }}</span>
        </div>
        <div class="grid grid-cols-7">
          <div
            v-for="d in days"
            :key="d.getTime()"
            class="flex min-h-[92px] flex-col gap-0.5 border-b border-s border-(--ui-border) p-1 first:border-s-0 [&:nth-child(7n+1)]:border-s-0 max-sm:min-h-[64px]"
            :class="d.getMonth() !== anchor.getMonth() ? 'bg-(--ui-bg-elevated)/50' : ''"
          >
            <button
              type="button"
              class="flex size-7 items-center justify-center self-start rounded-full text-[13px] font-semibold tabular-nums"
              :class="isToday(d) ? 'bg-(--app-accent) text-(--ui-bg)' : d.getMonth() !== anchor.getMonth() ? 'text-(--ui-text-dimmed)' : 'text-(--ui-text-highlighted)'"
              :aria-label="moments.day(isoDay(d), true)"
              @click="go({ view: 'day', date: isoDay(d) })"
            >{{ d.getDate() }}</button>
            <button
              v-for="e in shown.filter((x) => onDay(x, d)).slice(0, 3)"
              :key="e.id"
              type="button"
              class="truncate rounded-md bg-(--app-tint) px-1.5 py-0.5 text-start text-[11.5px] font-medium text-(--app-on-tint) max-sm:hidden"
              @click="openEvent(e.id)"
            ><template v-if="!e.all_day">{{ hm(e.start_at) }} </template>{{ say(e, 'title') }}</button>
            <span v-if="shown.filter((x) => onDay(x, d)).length > 3" class="px-1.5 text-[11.5px] text-(--ui-text-muted) max-sm:hidden">{{ $t('agenda.more', { n: shown.filter((x) => onDay(x, d)).length - 3 }) }}</span>
            <span v-if="shown.some((x) => onDay(x, d))" class="mx-auto size-1.5 rounded-full bg-(--app-accent) sm:hidden" aria-hidden="true" />
          </div>
        </div>
      </section>

      <template #fab>
        <div class="flex flex-col items-center gap-3">
          <UButton icon="i-lucide-scan-text" size="lg" color="neutral" variant="outline" class="rounded-full bg-(--ui-bg) shadow-lg" :aria-label="$t('scan.button')" @click="scanning = true" />
          <UButton icon="i-lucide-plus" size="xl" color="neutral" class="rounded-full shadow-lg" :aria-label="$t('agenda.new')" @click="newOn()" />
        </div>
      </template>
    </AppFrame>
    <AgendaEventSheet v-model:open="sheet" :event="current" :draft="draft" :scan="scanned" :people="people" @saved="saved" @deleted="(e: AgendaEvent) => { deleted(e); loadDrafts() }" />
    <ScanDialog v-model:open="scanning" source="agenda" @review="reviewScan" @created="() => { load(); loadDrafts() }" />
  </AppGate>
</template>
