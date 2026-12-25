<script setup lang="ts">
import type { TempoItem } from '~/utils/types'
import type { TempoDraft } from '~/utils/quickentry'
import type { LinkedDocument, TempoScanPrefill } from '~/utils/scanprefill'

// Creating or changing a reminder (D-190, design 08 "Tempo"): first date, repetition (every n days, weeks,
// months or years, until an optional end), amount (a record only: Tempo never pays anything), reminder days
// and hour. Dates on the 29th–31st fall on the last day of shorter months; the sheet says so.
// Smart Scan (D-192): a scan's proposal opens here with the fields to check highlighted. Without a due date or a
// title it can be kept as a draft (no reminders, not shared, never marked paid). A receipt says it was paid; that
// is noted, and nothing is marked paid. The original is saved in Drive only when the reminder is saved.
const props = defineProps<{ item?: TempoItem | null; draft?: TempoDraft | null; scan?: TempoScanPrefill | null }>()
const emit = defineEmits<{ saved: [TempoItem, boolean] }>()
const open = defineModel<boolean>('open', { default: false })
const { t } = useI18n()
const api = useApi()
const toast = useToast()
const errorText = useErrorText()
const { session } = useSession()
const smartScan = useSmartScan()
const fromScan = computed(() => !props.item && !!props.scan)
const check = (field: string) => fromScan.value && !!props.scan?.uncertain.includes(field)
const linked = ref<LinkedDocument | null>(null)
const unlinked = ref(false)
let saved = false

const FREQS = ['none', 'daily', 'weekly', 'monthly', 'yearly'] as const
const DAYS = [0, 1, 3, 7, 14, 30]
const CURRENCIES = ['CHF', 'EUR', 'USD', 'GBP']
const form = reactive({
  title: '',
  due: '',
  freq: 'none' as (typeof FREQS)[number],
  interval: 1,
  until: '',
  amount: '',
  currency: 'CHF',
  remindDays: [1, 0] as number[],
  remindTime: '09:00',
  notes: '',
})
// Title and notes are read in this person's language and sent back as they were written unless rewritten.
const titleText = useWording(() => props.item, 'title', toRef(form, 'title'))
const notesText = useWording(() => props.item, 'notes', toRef(form, 'notes'))
watch(open, (v) => {
  if (!v) {
    if (props.scan && !saved) smartScan.discard(props.scan.analysis)
    return
  }
  saved = false
  const i = props.item
  const d = props.draft
  const sc = props.scan
  linked.value = i?.document ?? null
  unlinked.value = false
  titleText.fill()
  notesText.fill()
  if (i) {
    Object.assign(form, {
      due: i.occurrence || i.anchor || '',
      freq: i.repeat?.freq || 'none',
      interval: i.repeat?.interval || 1,
      until: i.repeat?.until || '',
      amount: i.amount === null ? '' : String(i.amount),
      currency: i.currency || 'CHF',
      remindDays: [...i.remind_days],
      remindTime: i.remind_time,
    })
  } else if (sc) {
    Object.assign(form, {
      title: sc.title,
      due: sc.due || '',
      freq: sc.repeat?.freq || 'none',
      interval: sc.repeat?.interval || 1,
      until: '',
      amount: sc.amount == null ? '' : String(sc.amount),
      currency: sc.currency || 'CHF',
      remindDays: [1, 0],
      remindTime: '09:00',
      notes: sc.notes,
    })
  } else {
    Object.assign(form, {
      title: d?.title || '',
      due: d?.due || isoDay(new Date()),
      freq: d?.repeat?.freq || 'none',
      interval: d?.repeat?.interval || 1,
      until: '',
      amount: d?.amount == null ? '' : String(d.amount),
      currency: d?.currency || 'CHF',
      remindDays: d?.remindDays ? [...d.remindDays, 0].filter((x, n, a) => a.indexOf(x) === n) : [1, 0],
      remindTime: '09:00',
      notes: '',
    })
  }
})
const freqItems = computed(() => FREQS.map((f) => ({ value: f, label: t(`tempo.freq.${f}`) })))
const monthEnd = computed(() => form.freq === 'monthly' && Number(form.due.slice(8, 10)) > 28)
const leapDay = computed(() => form.freq === 'yearly' && form.due.slice(5) === '02-29')
function toggleDay(d: number) {
  form.remindDays = form.remindDays.includes(d) ? form.remindDays.filter((x) => x !== d) : [...form.remindDays, d].sort((a, b) => b - a)
}
const dayLabel = (d: number) => (d === 0 ? t('tempo.remindSameDay') : d === 7 ? t('tempo.remindWeek') : t('tempo.remindDaysBefore', { n: d }, d))
const valid = computed(() => !!form.title.trim() && !!form.due && (form.amount === '' || Number(form.amount) >= 0) && (!form.until || form.until >= form.due))
// A scan's proposal, or a draft being changed, can be kept as a draft while the title or the date is missing.
const draftable = computed(() => fromScan.value || !!props.item?.draft)
const asDraft = computed(() => draftable.value && !valid.value && (form.amount === '' || Number(form.amount) >= 0))

const saving = ref(false)
async function save() {
  if (!valid.value && !asDraft.value) return
  saving.value = true
  const amount = form.amount === '' ? null : Number(form.amount)
  const body: Record<string, unknown> = {
    title: titleText.written(),
    notes: notesText.written() || null,
    due: form.due || null,
    repeat: form.freq === 'none' ? null : { freq: form.freq, interval: Math.max(1, Math.min(99, Number(form.interval) || 1)), until: form.until || null },
    amount,
    currency: amount === null ? null : form.currency,
    remind_days: form.remindDays,
    remind_time: form.remindTime,
    time_zone: props.item?.time_zone || session.value?.user.time_zone || deviceZone(),
  }
  if (draftable.value) body.draft = asDraft.value
  if (asDraft.value && body.repeat && !form.due) body.repeat = null
  if (props.item && unlinked.value) body.document = null
  try {
    const sc = fromScan.value ? props.scan! : null
    if (sc) {
      body.scan = sc.analysis
      // The original goes to Drive first; if that fails nothing is saved and the person can try again.
      body.document = sc.original ? await smartScan.saveOriginal(sc.original) : sc.document
    }
    const res = props.item
      ? await api.patch<TempoItem>(`/tempo/items/${props.item.id}`, body)
      : await api.post<TempoItem>('/tempo/items', { id: newId(), ...body })
    saved = true
    if (sc) smartScan.discard(sc.analysis)
    open.value = false
    emit('saved', res, !props.item)
  } catch (e) {
    toast.add({ title: errorText(e), color: 'error' })
  } finally {
    saving.value = false
  }
}
</script>

<template>
  <USlideover v-model:open="open" :title="item ? (item.draft ? $t('scan.draftTitle') : $t('tempo.editTitle')) : $t('tempo.newTitle')" :ui="{ content: 'max-w-md' }">
    <template #body>
      <form id="tempo-item" class="flex flex-col gap-4" @submit.prevent="save">
        <p v-if="fromScan" class="flex gap-2 rounded-2xl bg-(--ui-bg-elevated) p-3 text-sm text-(--ui-text)"><UIcon name="i-lucide-scan-text" class="mt-0.5 size-4 shrink-0 text-(--cloudy-icon)" />{{ scan!.uncertain.length ? $t('scan.checkFields') : $t('scan.fromScan') }}</p>
        <p v-else-if="item?.draft" class="flex gap-2 rounded-2xl bg-(--tint-mem) p-3 text-sm text-(--fg-mem)"><UIcon name="i-lucide-file-pen-line" class="mt-0.5 size-4 shrink-0" />{{ $t('scan.draftNoteTempo') }}</p>
        <p v-if="fromScan && scan!.paid" class="flex gap-2 rounded-2xl bg-(--tint-ok) p-3 text-sm text-(--fg-ok)"><UIcon name="i-lucide-receipt" class="mt-0.5 size-4 shrink-0" />{{ $t('scan.receiptNote') }}</p>
        <UFormField :label="$t('tempo.fieldTitle')" required :hint="check('title') ? $t('scan.check') : undefined" :ui="{ hint: 'text-(--fg-mem) font-medium' }">
          <UInput v-model="form.title" :dir="form.title ? 'auto' : undefined" class="w-full" :class="check('title') ? 'scan-check' : ''" maxlength="140" />
          <Translation v-if="item" app="tempo" kind="item" :row="item" field="title" can-edit :edit="titleText" class="mt-1" />
        </UFormField>
        <UFormField :label="item?.repeat ? $t('tempo.nextDate') : $t('tempo.dueDate')" required :hint="check('due') ? $t('scan.check') : undefined" :ui="{ hint: 'text-(--fg-mem) font-medium' }">
          <UInput v-model="form.due" type="date" class="w-full" :class="check('due') ? 'scan-check' : ''" />
          <p v-if="fromScan && !scan!.due" class="mt-1.5 text-[13px] text-(--fg-mem)">{{ $t('scan.noDue') }}</p>
        </UFormField>
        <div class="grid grid-cols-[1fr_auto] gap-3">
          <UFormField :label="$t('tempo.repeat')" :hint="check('repeat') ? $t('scan.check') : undefined" :ui="{ hint: 'text-(--fg-mem) font-medium' }">
            <USelect v-model="form.freq" :items="freqItems" class="w-full" :class="check('repeat') ? 'scan-check' : ''" />
          </UFormField>
          <UFormField v-if="form.freq !== 'none'" :label="$t('tempo.every')">
            <UInputNumber v-model="form.interval" :min="1" :max="99" class="w-28" />
          </UFormField>
        </div>
        <p v-if="monthEnd" class="text-[13px] text-(--ui-text-muted)">{{ $t('tempo.monthEndNote') }}</p>
        <p v-if="leapDay" class="text-[13px] text-(--ui-text-muted)">{{ $t('tempo.leapNote') }}</p>
        <UFormField v-if="form.freq !== 'none'" :label="$t('tempo.until')" :hint="$t('common.optional')">
          <UInput v-model="form.until" type="date" class="w-full" :min="form.due" />
        </UFormField>
        <div class="grid grid-cols-[1fr_auto] gap-3">
          <UFormField :label="$t('tempo.amount')" :hint="check('amount') ? $t('scan.check') : $t('common.optional')" :ui="check('amount') ? { hint: 'text-(--fg-mem) font-medium' } : undefined">
            <UInput v-model="form.amount" type="number" min="0" step="0.01" inputmode="decimal" class="w-full" :class="check('amount') ? 'scan-check' : ''" />
          </UFormField>
          <UFormField :label="$t('tempo.currency')">
            <USelect v-model="form.currency" :items="CURRENCIES" class="w-28" />
          </UFormField>
        </div>
        <p class="text-[13px] text-(--ui-text-muted)">{{ $t('tempo.recordOnly') }}</p>
        <fieldset>
          <legend class="mb-2 text-sm font-medium text-(--ui-text-highlighted)">{{ $t('tempo.remind') }}</legend>
          <div class="flex flex-wrap gap-2">
            <UButton
              v-for="d in DAYS"
              :key="d"
              size="sm"
              color="neutral"
              class="rounded-full"
              :variant="form.remindDays.includes(d) ? 'solid' : 'outline'"
              :aria-pressed="form.remindDays.includes(d)"
              @click="toggleDay(d)"
            >{{ dayLabel(d) }}</UButton>
          </div>
        </fieldset>
        <UFormField :label="$t('tempo.remindAt')">
          <UInput v-model="form.remindTime" type="time" class="w-36" />
        </UFormField>
        <UFormField :label="$t('tempo.notes')">
          <UTextarea v-model="form.notes" :dir="form.notes ? 'auto' : undefined" class="w-full" :rows="3" maxlength="2000" />
          <Translation v-if="item" app="tempo" kind="item" :row="item" field="notes" can-edit :edit="notesText" class="mt-1" />
        </UFormField>
        <ScanDocument v-if="fromScan" :document="null" :pending="scan!.original ? $t('scan.willSave', { folder: scan!.original.folderName }) : scan!.documentName" :linking="!scan!.original" />
        <ScanDocument v-else-if="linked && !unlinked" :document="linked" removable @remove="unlinked = true" />
      </form>
    </template>
    <template #footer>
      <div class="flex w-full justify-end gap-2">
        <UButton color="neutral" variant="ghost" @click="open = false">{{ $t('common.cancel') }}</UButton>
        <UButton type="submit" form="tempo-item" color="neutral" :loading="saving" :disabled="!valid && !asDraft">{{ asDraft ? $t('scan.saveDraft') : $t('common.save') }}</UButton>
      </div>
    </template>
  </USlideover>
</template>
