<script setup lang="ts">
import type { TempoItem } from '~/utils/types'

// One reminder (design 09 "Assurance ménage"): when it is due, what repeats, the amount, when it reminds,
// the main action (paid or done), snoozing this occurrence, and the history of what was recorded. A draft from
// Smart Scan (D-192) says what is missing and offers to complete it; a linked Drive document opens in Drive.
const props = defineProps<{ item: TempoItem; canEdit: boolean; busy: boolean }>()
const emit = defineEmits<{ complete: []; snooze: [number]; edit: []; share: []; remove: []; reopen: [string] }>()
const { t } = useI18n()
const { say } = useWords()
const moments = useMoments()

const due = computed(() => {
  const i = props.item
  if (i.draft) return { text: t('scan.draft'), cls: 'bg-(--tint-mem) text-(--fg-mem)' }
  if (i.finished || !i.due || i.days_left === null) return { text: t('tempo.finished'), cls: 'bg-(--ui-bg-elevated) text-(--ui-text-muted)' }
  const d = i.days_left
  if (d < 0) return { text: t('tempo.late', { n: -d }, -d), cls: 'bg-(--tint-err) text-(--fg-err)' }
  if (d <= 1) return { text: moments.daysFrom(d), cls: 'bg-(--app-tint) text-(--app-on-tint)' }
  return { text: t('tempo.inDays', { n: d }, d), cls: 'bg-(--app-tint) text-(--app-on-tint)' }
})
const repeat = computed(() => {
  const r = props.item.repeat
  if (!r) return t('tempo.once')
  const base = r.interval === 1 ? t(`tempo.every1.${r.freq}`) : t(`tempo.everyN.${r.freq}`, { n: r.interval })
  return r.until ? t('tempo.untilDate', { rule: base, date: moments.day(r.until) }) : base
})
const reminders = computed(() => {
  const days = [...props.item.remind_days].sort((a, b) => b - a)
  if (!days.length) return t('tempo.noReminder')
  const parts = days.map((d) => (d === 0 ? t('tempo.remindSameDay') : d === 7 ? t('tempo.remindWeek') : t('tempo.remindDaysBefore', { n: d }, d)))
  return t('tempo.remindLine', { days: parts.join(', '), time: moments.time(`2000-01-01T${props.item.remind_time}`) })
})
const paid = computed(() => props.item.amount !== null)
</script>

<template>
  <div class="flex flex-col gap-4">
    <div>
      <h2 class="font-title text-2xl font-semibold tracking-[-0.02em] text-(--ui-text-highlighted)">{{ say(item, 'title') || $t('scan.untitled') }}</h2>
      <Translation app="tempo" kind="item" :row="item" field="title" :can-edit="item.role !== 'viewer'" />
      <p class="mt-1 flex flex-wrap items-center gap-2 text-[13px] text-(--ui-text-muted)">
        <span class="rounded-full px-2.5 py-0.5 font-semibold" :class="due.cls">{{ due.text }}</span>
        <span v-if="item.due">{{ $t('tempo.dueOn', { date: moments.day(item.due, true) }) }}</span>
        <span v-if="item.snoozed && item.occurrence">· {{ $t('tempo.movedFrom', { date: moments.day(item.occurrence) }) }}</span>
      </p>
    </div>
    <div v-if="item.draft" class="flex flex-col gap-2 rounded-2xl bg-(--tint-mem) p-3.5 text-sm text-(--fg-mem)">
      <p>{{ $t('scan.draftNoteTempo') }}</p>
      <UButton v-if="canEdit" color="neutral" icon="i-lucide-pencil" class="self-start" @click="emit('edit')">{{ $t('scan.complete') }}</UButton>
    </div>
    <ul class="flex flex-col gap-2 rounded-2xl bg-(--ui-bg-elevated) p-3.5 text-sm text-(--ui-text)">
      <li class="flex items-start gap-2.5"><UIcon name="i-lucide-repeat" class="mt-0.5 size-4 shrink-0 text-(--cloudy-icon)" />{{ repeat }}<template v-if="paid"> · {{ moments.money(item.amount!, item.currency || '') }}</template></li>
      <li class="flex items-start gap-2.5"><UIcon name="i-lucide-bell" class="mt-0.5 size-4 shrink-0 text-(--cloudy-icon)" />{{ reminders }}</li>
      <li v-if="item.repeat && item.occurrence" class="flex items-start gap-2.5"><UIcon name="i-lucide-calendar" class="mt-0.5 size-4 shrink-0 text-(--cloudy-icon)" />{{ $t('tempo.thenAuto') }}</li>
      <li v-if="item.notes" class="flex items-start gap-2.5 whitespace-pre-line"><UIcon name="i-lucide-notebook-pen" class="mt-0.5 size-4 shrink-0 text-(--cloudy-icon)" /><span class="min-w-0 flex-1"><span dir="auto" class="block">{{ say(item, 'notes') }}</span><Translation app="tempo" kind="item" :row="item" field="notes" :can-edit="item.role !== 'viewer'" /></span></li>
      <li v-if="item.people.length" class="flex items-center gap-2.5"><UIcon name="i-lucide-users" class="size-4 shrink-0 text-(--cloudy-icon)" />
        <span class="flex -space-x-1.5 rtl:space-x-reverse"><CollabAvatar v-for="p in [item.owner, ...item.people]" :key="p?.id" :person="p" size="xs" /></span>
      </li>
    </ul>
    <ScanDocument v-if="item.document" :document="item.document" />
    <template v-if="canEdit && item.occurrence && !item.finished">
      <UButton size="xl" color="neutral" block icon="i-lucide-check" :loading="busy" @click="emit('complete')">{{ paid ? $t('tempo.markPaid') : $t('tempo.markDone') }}</UButton>
      <div class="flex flex-wrap items-center gap-2 text-[13px] text-(--ui-text-muted)">
        <span>{{ $t('tempo.snooze') }}</span>
        <UButton size="xs" color="neutral" variant="outline" :disabled="busy" @click="emit('snooze', 1)">{{ $t('tempo.snoozeTomorrow') }}</UButton>
        <UButton size="xs" color="neutral" variant="outline" :disabled="busy" @click="emit('snooze', 3)">{{ $t('tempo.snoozeDays', { n: 3 }) }}</UButton>
        <UButton size="xs" color="neutral" variant="outline" :disabled="busy" @click="emit('snooze', 7)">{{ $t('tempo.snoozeWeek') }}</UButton>
      </div>
    </template>
    <section v-if="item.history?.length" :aria-label="$t('tempo.history')">
      <h3 class="mb-1.5 text-[12px] font-semibold uppercase tracking-[0.06em] text-(--ui-text-muted)">{{ $t('tempo.history') }}</h3>
      <ul class="flex flex-col gap-1 text-[13px] text-(--ui-text-muted)">
        <li v-for="(h, n) in item.history.slice(0, 8)" :key="h.occurrence" class="flex items-center gap-2">
          <UIcon name="i-lucide-circle-check" class="size-4 shrink-0 text-(--fg-ok)" />
          <span class="flex-1">{{ $t(`tempo.lastStatus.${h.status}`, { date: moments.day(h.occurrence) }) }}<template v-if="h.by"> · {{ h.by.name.split(' ')[0] }}</template></span>
          <UButton v-if="n === 0 && canEdit" size="xs" color="neutral" variant="ghost" :disabled="busy" @click="emit('reopen', h.occurrence)">{{ $t('common.undo') }}</UButton>
        </li>
      </ul>
    </section>
    <div class="flex flex-wrap gap-2 border-t border-(--ui-border) pt-3">
      <UButton v-if="canEdit" size="sm" color="neutral" variant="ghost" icon="i-lucide-pencil" @click="emit('edit')">{{ $t('tempo.edit') }}</UButton>
      <UButton v-if="!item.draft" size="sm" color="neutral" variant="ghost" icon="i-lucide-users" @click="emit('share')">{{ item.role === 'owner' ? $t('collab.share') : $t('collab.people') }}</UButton>
      <UButton size="sm" color="error" variant="ghost" icon="i-lucide-trash-2" class="ms-auto" @click="emit('remove')">{{ item.role === 'owner' ? $t('tempo.delete') : $t('collab.leave') }}</UButton>
    </div>
  </div>
</template>
