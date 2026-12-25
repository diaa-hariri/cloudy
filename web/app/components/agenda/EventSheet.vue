<script setup lang="ts">
import type { AgendaConflict, AgendaEvent, Person } from '~/utils/types'
import type { AgendaDraft } from '~/utils/quickentry'
import type { AgendaScanPrefill, LinkedDocument } from '~/utils/scanprefill'

// Creating, confirming and changing an appointment (D-190, design 07 "Agenda" sheet). A quick-entry draft
// opens here already filled in: the person checks what was understood and saves. When the sentence left
// something open (no day; 3/1 read as 3 January or 1 March), the sheet asks before saving. People already busy
// at that time are mentioned, never refused. Times are wall-clock times in the appointment's zone (the
// account's, else the device's): the server keeps them across clock changes.
// Smart Scan (D-192): a scan's proposal opens here with the fields to check highlighted; nothing is invented (a card
// without a time leaves the time empty). What is still missing can be saved as a draft: no reminders, nobody else,
// out of the calendar until completed. The original is saved in Drive only when the appointment is saved.
const props = defineProps<{ event?: AgendaEvent | null; draft?: (AgendaDraft & { alt?: string | null }) | null; scan?: AgendaScanPrefill | null; people: Person[] }>()
const emit = defineEmits<{ saved: [AgendaEvent, boolean]; deleted: [AgendaEvent] }>()
const open = defineModel<boolean>('open', { default: false })
const { t } = useI18n()
const { say } = useWords()
const api = useApi()
const toast = useToast()
const errorText = useErrorText()
const moments = useMoments()
const { session } = useSession()
const zone = computed(() => props.event?.time_zone || session.value?.user.time_zone || deviceZone())
const readOnly = computed(() => props.event?.role === 'viewer')
const isOwner = computed(() => !props.event || props.event.role === 'owner')
const smartScan = useSmartScan()
const fromScan = computed(() => !props.event && !!props.scan)
const check = (field: string) => fromScan.value && !!props.scan?.uncertain.includes(field)
const linked = ref<LinkedDocument | null>(null)
const unlinked = ref(false)
let saved = false

const REMINDERS = [0, 10, 30, 60, 1440, 10080]
const form = reactive({
  title: '',
  allDay: false,
  date: '',
  endDate: '',
  start: '09:00',
  end: '10:00',
  location: '',
  notes: '',
  people: [] as string[],
  reminders: [60] as number[],
})
// Title and notes are read in this person's language and sent back as they were written unless rewritten.
const titleText = useWording(() => props.event, 'title', toRef(form, 'title'))
const notesText = useWording(() => props.event, 'notes', toRef(form, 'notes'))
const orderChoice = ref<'a' | 'b'>('a')
const altDate = ref<string | null>(null)

function addMinutes(hhmm: string, minutes: number) {
  const [h, m] = hhmm.split(':').map(Number)
  const v = Math.min(23 * 60 + 59, h! * 60 + m! + minutes)
  return `${String(Math.floor(v / 60)).padStart(2, '0')}:${String(v % 60).padStart(2, '0')}`
}
let filling = false
watch(open, (v) => {
  if (!v) {
    // A scan's proposal closed without saving: its temporary files go now.
    if (props.scan && !saved) smartScan.discard(props.scan.analysis)
    return
  }
  saved = false
  filling = true
  const e = props.event
  const d = props.draft
  const sc = props.scan
  const today = isoDay(new Date())
  linked.value = e?.document ?? null
  unlinked.value = false
  titleText.fill()
  notesText.fill()
  if (e) {
    // A draft may have no day or time yet.
    const timed = !e.all_day && !!e.start_local
    Object.assign(form, {
      allDay: e.all_day,
      date: e.all_day ? e.start_date || '' : e.start_local?.slice(0, 10) || '',
      endDate: e.all_day ? e.end_date || '' : e.end_local?.slice(0, 10) || '',
      start: timed ? e.start_local.slice(11, 16) : e.draft && !e.all_day ? '' : '09:00',
      end: timed ? e.end_local.slice(11, 16) : e.draft && !e.all_day ? '' : '10:00',
      location: e.location || '',
      people: e.people.map((p) => p.id),
      reminders: [...e.reminders],
    })
  } else if (sc) {
    const me = session.value?.user.id
    Object.assign(form, {
      title: sc.title,
      allDay: false,
      date: sc.date || '',
      endDate: sc.date || '',
      start: sc.start || '',
      end: sc.end || (sc.start ? addMinutes(sc.start, 60) : ''),
      location: sc.location || '',
      notes: sc.notes,
      people: sc.people.filter((p) => p !== me),
      reminders: [60],
    })
  } else {
    const me = session.value?.user.id
    Object.assign(form, {
      title: d?.title || '',
      allDay: !!d && !d.time && !!d.date,
      date: d?.date || today,
      endDate: d?.date || today,
      start: d?.time || '09:00',
      end: addMinutes(d?.time || '09:00', 60),
      location: d?.location || '',
      notes: '',
      people: (d?.people || []).filter((p) => p !== 'me' && p !== me),
      reminders: [60],
    })
  }
  altDate.value = d?.alt ?? null
  orderChoice.value = 'a'
  checkConflicts()
  // After the watchers this filling triggers (queued before this callback's nextTick).
  nextTick(() => (filling = false))
})
watch(orderChoice, (c) => {
  if (!props.draft?.date || !altDate.value) return
  form.date = c === 'a' ? props.draft.date : altDate.value
  form.endDate = form.date
})
watch(() => form.start, (s, old) => {
  // Moving the start keeps the duration.
  if (!old || filling) return
  const dur = minutesOf(form.end) - minutesOf(old)
  if (dur > 0) form.end = addMinutes(s, dur)
})
const minutesOf = (hhmm: string) => Number(hhmm.slice(0, 2)) * 60 + Number(hhmm.slice(3, 5))

const others = computed(() => props.people.filter((p) => !p.me && p.id !== props.event?.owner?.id))
function togglePerson(id: string) {
  form.people = form.people.includes(id) ? form.people.filter((p) => p !== id) : [...form.people, id]
}
function toggleReminder(m: number) {
  if (form.reminders.includes(m)) form.reminders = form.reminders.filter((x) => x !== m)
  else if (form.reminders.length < 5) form.reminders = [...form.reminders, m].sort((a, b) => a - b)
}
const reminderLabel = (m: number) =>
  m === 0 ? t('agenda.remindAtStart') : m < 60 ? t('agenda.remindMinutes', { n: m }) : m < 1440 ? t('agenda.remindHours', { n: m / 60 }, m / 60) : m < 10080 ? t('agenda.remindDays', { n: m / 1440 }, m / 1440) : t('agenda.remindWeek')

const conflicts = ref<AgendaConflict[]>([])
let timer: ReturnType<typeof setTimeout> | undefined
function checkConflicts() {
  clearTimeout(timer)
  conflicts.value = []
  if (form.allDay || !form.date || !valid.value) return
  timer = setTimeout(async () => {
    const q = new URLSearchParams({
      start_local: `${form.date}T${form.start}`,
      end_local: `${form.date}T${form.end}`,
      time_zone: zone.value,
      people: form.people.join(','),
      ...(props.event ? { exclude: props.event.id } : {}),
    })
    conflicts.value = (await api.get<{ conflicts: AgendaConflict[] }>(`/agenda/conflicts?${q}`).catch(() => ({ conflicts: [] }))).conflicts
  }, 350)
}
watch(() => [form.date, form.start, form.end, form.allDay, form.people.join()], checkConflicts)
const conflictText = computed(() =>
  conflicts.value.map((c) => (c.title ? t('agenda.conflictWith', { title: say(c, 'title'), time: moments.instant(c.start_at) }) : t('agenda.conflictBusy', { time: moments.instant(c.start_at) }))),
)

const valid = computed(() => {
  if (!form.title.trim() || !form.date) return false
  if (form.allDay) return !form.endDate || form.endDate >= form.date
  return !!form.start && !!form.end && minutesOf(form.end) > minutesOf(form.start)
})
// A scan's proposal, or a draft being changed, can be kept as a draft while something is missing.
const draftable = computed(() => fromScan.value || !!props.event?.draft)
const asDraft = computed(() => draftable.value && !valid.value)
const saving = ref(false)
function draftBody() {
  // Kept: what is there. A day without a time is kept as a day (all-day) until the time is known.
  const timed = !form.allDay && form.date && form.start
  return {
    draft: true,
    title: titleText.written(),
    location: form.location.trim() || null,
    notes: notesText.written() || null,
    all_day: !timed && !!form.date,
    ...(timed
      ? { start_local: `${form.date}T${form.start}`, ...(form.end && minutesOf(form.end) > minutesOf(form.start) ? { end_local: `${form.date}T${form.end}` } : {}) }
      : form.date ? { start_date: form.date, end_date: form.allDay && form.endDate >= form.date ? form.endDate : form.date } : {}),
    time_zone: zone.value,
    reminders: form.reminders,
  }
}
function body() {
  return {
    title: titleText.written(),
    location: form.location.trim() || null,
    notes: notesText.written() || null,
    all_day: form.allDay,
    ...(form.allDay
      ? { start_date: form.date, end_date: form.endDate || form.date }
      : { start_local: `${form.date}T${form.start}`, end_local: `${form.date}T${form.end}` }),
    time_zone: zone.value,
    reminders: form.reminders,
    people: form.people.map((id) => ({ id, role: 'editor' })),
  }
}
async function save() {
  if (!valid.value && !asDraft.value) return
  saving.value = true
  try {
    const sc = fromScan.value ? props.scan! : null
    const payload: Record<string, unknown> = asDraft.value ? draftBody() : { ...body(), ...(draftable.value ? { draft: false } : {}) }
    if (props.event && !isOwner.value) delete payload.people
    if (props.event && unlinked.value) payload.document = null
    if (sc) {
      payload.scan = sc.analysis
      // The original goes to Drive first; if that fails nothing is saved and the person can try again.
      payload.document = sc.original ? await smartScan.saveOriginal(sc.original) : sc.document
    }
    const res = props.event
      ? await api.patch<{ event: AgendaEvent }>(`/agenda/events/${props.event.id}`, payload)
      : await api.post<{ event: AgendaEvent }>('/agenda/events', { id: newId(), ...payload })
    saved = true
    if (sc) smartScan.discard(sc.analysis)
    open.value = false
    emit('saved', res.event, !props.event)
  } catch (e) {
    toast.add({ title: errorText(e), color: 'error' })
  } finally {
    saving.value = false
  }
}
async function remove() {
  const e = props.event!
  try {
    await api.del(`/agenda/events/${e.id}`)
    open.value = false
    emit('deleted', e)
  } catch (err) {
    toast.add({ title: errorText(err), color: 'error' })
  }
}
const otherZone = computed(() => (zone.value !== deviceZone() ? zone.value : null))
</script>

<template>
  <USlideover v-model:open="open" :title="event ? (readOnly ? say(event, 'title') : event.draft ? $t('scan.draftTitle') : $t('agenda.editTitle')) : $t('agenda.newTitle')" :ui="{ content: 'max-w-md' }">
    <template #body>
      <form id="agenda-event" class="flex flex-col gap-4" @submit.prevent="save">
        <p v-if="fromScan" class="flex gap-2 rounded-2xl bg-(--ui-bg-elevated) p-3 text-sm text-(--ui-text)"><UIcon name="i-lucide-scan-text" class="mt-0.5 size-4 shrink-0 text-(--cloudy-icon)" />{{ scan!.uncertain.length ? $t('scan.checkFields') : $t('scan.fromScan') }}</p>
        <p v-else-if="event?.admin_view" class="flex gap-2 rounded-2xl bg-(--ui-bg-elevated) p-3 text-sm text-(--ui-text)" data-testid="agenda-admin-view-note">
          <UIcon name="i-lucide-eye" class="mt-0.5 size-4 shrink-0 text-(--cloudy-icon)" />{{ $t('agenda.adminViewNote', { name: event.owner?.name || '' }) }}
        </p>
        <p v-else-if="event?.draft" class="flex gap-2 rounded-2xl bg-(--tint-mem) p-3 text-sm text-(--fg-mem)"><UIcon name="i-lucide-file-pen-line" class="mt-0.5 size-4 shrink-0" />{{ $t('scan.draftNote') }}</p>
        <!-- What the sentence left open is asked first. -->
        <div v-if="!event && draft?.ambiguous.includes('order') && altDate" class="rounded-2xl bg-(--tint-mem) p-3 text-sm text-(--fg-mem)" role="group" :aria-label="$t('agenda.whichDay')">
          <p class="mb-2 font-medium">{{ $t('agenda.whichDay') }}</p>
          <div class="flex gap-2">
            <UButton size="sm" :variant="orderChoice === 'a' ? 'solid' : 'outline'" color="neutral" @click="orderChoice = 'a'">{{ moments.day(draft.date!, true) }}</UButton>
            <UButton size="sm" :variant="orderChoice === 'b' ? 'solid' : 'outline'" color="neutral" @click="orderChoice = 'b'">{{ moments.day(altDate, true) }}</UButton>
          </div>
        </div>
        <p v-if="!event && draft?.ambiguous.includes('date')" class="rounded-2xl bg-(--tint-mem) p-3 text-sm font-medium text-(--fg-mem)">{{ $t('agenda.noDay') }}</p>

        <UFormField :label="$t('agenda.fieldTitle')" required :hint="check('title') ? $t('scan.check') : undefined" :ui="{ hint: 'text-(--fg-mem) font-medium' }">
          <p v-if="event && readOnly" class="text-[15px] text-(--ui-text-highlighted)" dir="auto">{{ say(event, 'title') }}</p>
          <UInput v-else v-model="form.title" :dir="form.title ? 'auto' : undefined" class="w-full" :class="check('title') ? 'scan-check' : ''" maxlength="140" :disabled="readOnly" />
          <Translation v-if="event" app="agenda" kind="event" :row="event" field="title" :can-edit="!readOnly" :edit="readOnly ? undefined : titleText" class="mt-1" />
        </UFormField>
        <USwitch v-model="form.allDay" :label="$t('agenda.allDay')" :disabled="readOnly" />
        <div class="grid grid-cols-2 gap-3">
          <UFormField :label="form.allDay ? $t('agenda.firstDay') : $t('agenda.day')" :class="form.allDay ? '' : 'col-span-2'" :hint="check('date') ? $t('scan.check') : undefined" :ui="{ hint: 'text-(--fg-mem) font-medium' }">
            <UInput v-model="form.date" type="date" class="w-full" :class="check('date') ? 'scan-check' : ''" :disabled="readOnly" />
            <div v-if="fromScan && scan!.dates.length > 1" class="mt-2 flex flex-wrap gap-1.5" role="group" :aria-label="$t('scan.datesFound')">
              <UButton v-for="d in scan!.dates" :key="d" size="xs" color="neutral" class="rounded-full" :variant="form.date === d ? 'solid' : 'outline'" :aria-pressed="form.date === d" @click="form.date = d; form.endDate = d">{{ moments.day(d, true) }}</UButton>
            </div>
          </UFormField>
          <UFormField v-if="form.allDay" :label="$t('agenda.lastDay')">
            <UInput v-model="form.endDate" type="date" class="w-full" :min="form.date" :disabled="readOnly" />
          </UFormField>
          <template v-else>
            <UFormField :label="$t('agenda.starts')" :hint="check('start') ? $t('scan.check') : undefined" :ui="{ hint: 'text-(--fg-mem) font-medium' }"><UInput v-model="form.start" type="time" class="w-full" :class="check('start') ? 'scan-check' : ''" :disabled="readOnly" /></UFormField>
            <UFormField :label="$t('agenda.ends')" :error="form.start && form.end && minutesOf(form.end) <= minutesOf(form.start) ? $t('agenda.endAfterStart') : undefined">
              <UInput v-model="form.end" type="time" class="w-full" :disabled="readOnly" />
            </UFormField>
          </template>
        </div>
        <p v-if="otherZone" class="text-[13px] text-(--ui-text-muted)">{{ $t('agenda.inZone', { zone: otherZone }) }}</p>
        <ul v-if="conflictText.length" class="flex flex-col gap-1 rounded-2xl bg-(--tint-mem) p-3 text-sm text-(--fg-mem)" role="status">
          <li v-for="(c, n) in conflictText" :key="n" class="flex gap-2"><UIcon name="i-lucide-triangle-alert" class="mt-0.5 size-4 shrink-0" />{{ c }}</li>
        </ul>
        <p v-if="fromScan && form.date && !form.start && !form.allDay" class="text-[13px] text-(--fg-mem)">{{ $t('scan.noTime') }}</p>
        <UFormField :label="$t('agenda.location')" :hint="check('location') ? $t('scan.check') : undefined" :ui="{ hint: 'text-(--fg-mem) font-medium' }">
          <UInput v-model="form.location" icon="i-lucide-map-pin" class="w-full" :class="check('location') ? 'scan-check' : ''" maxlength="255" :disabled="readOnly" />
        </UFormField>
        <ScanDocument v-if="fromScan" :document="null" :pending="scan!.original ? $t('scan.willSave', { folder: scan!.original.folderName }) : scan!.documentName" :linking="!scan!.original" />
        <ScanDocument v-else-if="linked && !unlinked" :document="linked" :removable="!readOnly" @remove="unlinked = true" />
        <fieldset v-if="others.length && isOwner && !asDraft">
          <legend class="mb-2 text-sm font-medium text-(--ui-text-highlighted)">{{ $t('agenda.who') }}</legend>
          <div class="flex flex-wrap gap-2">
            <button
              v-for="p in others"
              :key="p.id"
              type="button"
              class="flex h-10 items-center gap-2 rounded-full border ps-1 pe-3.5 text-sm"
              :class="form.people.includes(p.id) ? 'border-(--app-accent) bg-(--app-tint) text-(--app-on-tint)' : 'border-(--ui-border) text-(--ui-text)'"
              :aria-pressed="form.people.includes(p.id)"
              @click="togglePerson(p.id)"
            ><CollabAvatar :person="p" />{{ p.name.split(' ')[0] }}</button>
          </div>
        </fieldset>
        <p v-else-if="event?.people.length" class="text-sm text-(--ui-text-muted)">
          {{ $t('agenda.withPeople', { names: [event.owner, ...event.people].filter(Boolean).map((p) => p!.name).join(', ') }) }}
        </p>
        <fieldset>
          <legend class="mb-2 text-sm font-medium text-(--ui-text-highlighted)">{{ $t('agenda.reminders') }}</legend>
          <div class="flex flex-wrap gap-2">
            <UButton
              v-for="m in REMINDERS"
              :key="m"
              size="sm"
              color="neutral"
              :variant="form.reminders.includes(m) ? 'solid' : 'outline'"
              class="rounded-full"
              :aria-pressed="form.reminders.includes(m)"
              :disabled="readOnly"
              @click="toggleReminder(m)"
            >{{ reminderLabel(m) }}</UButton>
          </div>
        </fieldset>
        <UFormField :label="$t('agenda.notes')">
          <p v-if="event?.notes && readOnly" class="whitespace-pre-wrap text-[15px] text-(--ui-text) [overflow-wrap:anywhere]" dir="auto">{{ say(event, 'notes') }}</p>
          <UTextarea v-else v-model="form.notes" :dir="form.notes ? 'auto' : undefined" class="w-full" :rows="3" maxlength="2000" :disabled="readOnly" />
          <Translation v-if="event" app="agenda" kind="event" :row="event" field="notes" :can-edit="!readOnly" :edit="readOnly ? undefined : notesText" class="mt-1" />
        </UFormField>
      </form>
    </template>
    <template #footer>
      <div class="flex w-full items-center gap-2">
        <UButton v-if="event && !event.admin_view" color="error" variant="ghost" icon="i-lucide-trash-2" @click="remove">
          {{ isOwner ? $t('agenda.delete') : $t('agenda.removeMine') }}
        </UButton>
        <span class="flex-1" />
        <UButton color="neutral" variant="ghost" @click="open = false">{{ readOnly ? $t('common.close') : $t('common.cancel') }}</UButton>
        <UButton v-if="!readOnly" type="submit" form="agenda-event" color="neutral" :loading="saving" :disabled="!valid && !asDraft">{{ asDraft ? $t('scan.saveDraft') : $t('common.save') }}</UButton>
      </div>
    </template>
  </USlideover>
</template>
