<script setup lang="ts">
import type { TempoItem } from '~/utils/types'

// One reminder in the list. Its own component, so that opening the panel redraws one row and not the whole list
// (the slide stuttered in Safari).
const props = defineProps<{ item: TempoItem; active: boolean; ringing: boolean; done: boolean }>()
const emit = defineEmits<{ complete: [item: TempoItem]; select: [id: string] }>()
const { t } = useI18n()
const { say } = useWords()
const moments = useMoments()
const i = computed(() => props.item)

const badge = computed((): { text: string; cls: string } => {
  const i = props.item
  if (i.draft) return { text: t('scan.draft'), cls: 'bg-(--tint-mem) text-(--fg-mem)' }
  if (i.finished || i.days_left === null) return { text: t('tempo.finished'), cls: 'bg-(--ui-bg-elevated) text-(--ui-text-muted)' }
  const d = i.days_left
  if (d < 0) return { text: t('tempo.late', { n: -d }, -d), cls: 'bg-(--tint-err) text-(--fg-err)' }
  if (d <= 1) return { text: moments.daysFrom(d), cls: 'bg-(--app-tint) text-(--app-on-tint)' }
  if (d <= 7) return { text: t('tempo.inDays', { n: d }, d), cls: 'bg-(--app-tint) text-(--app-on-tint)' }
  return { text: moments.day(i.due!), cls: 'bg-(--ui-bg-elevated) text-(--ui-text)' }
})
const repeat = computed(() => {
  const r = props.item.repeat
  if (!r) return t('tempo.once')
  return r.interval === 1 ? t(`tempo.every1.${r.freq}`) : t(`tempo.everyN.${r.freq}`, { n: r.interval })
})
const line = computed(() => [repeat.value, props.item.amount !== null ? moments.money(props.item.amount, props.item.currency || '') : ''].filter(Boolean).join(' · '))
</script>

<template>
  <div
    class="flex min-h-16 items-center gap-2 rounded-2xl border bg-(--ui-bg) pe-3"
    :class="active ? 'border-(--app-accent) ring-2 ring-(--app-tint)' : 'border-(--ui-border)'"
  >
    <button
      v-if="!i.finished && i.occurrence && i.role !== 'viewer'"
      type="button"
      class="flex size-12 shrink-0 items-center justify-center rounded-full"
      :aria-label="i.amount !== null ? $t('tempo.markPaidOf', { title: say(i, 'title') }) : $t('tempo.markDoneOf', { title: say(i, 'title') })"
      @click="emit('complete', i)"
    >
      <span v-if="ringing" class="mi-cb flex size-6 items-center justify-center rounded-full bg-(--app-accent) text-white"><UIcon name="i-lucide-check" class="size-4" /></span>
      <span v-else class="size-6 rounded-full border-2" :class="(i.days_left ?? 0) < 0 ? 'border-(--cloudy-late)' : 'border-(--ui-border-accented)'" />
    </button>
    <span v-else class="flex size-12 shrink-0 items-center justify-center text-(--ui-text-muted)"><UIcon :name="i.draft ? 'i-lucide-file-pen-line' : i.finished ? 'i-lucide-circle-check' : 'i-lucide-circle'" class="size-6" :class="i.draft ? 'text-(--fg-mem)' : ''" /></span>
    <button type="button" class="flex min-w-0 flex-1 items-center gap-3 py-2 text-start" @click="emit('select', i.id)">
      <span class="min-w-0 flex-1">
        <span class="block truncate font-medium text-(--ui-text-highlighted)">{{ say(i, 'title') || $t('scan.untitled') }}</span>
        <span class="flex items-center gap-1 truncate text-[13px] text-(--ui-text-muted)"><UIcon v-if="i.repeat" name="i-lucide-repeat" class="size-3.5 shrink-0" />{{ done && i.last ? $t(`tempo.lastStatus.${i.last.status}`, { date: moments.day(i.last.occurrence) }) : line }}</span>
      </span>
      <span class="shrink-0 rounded-full px-2.5 py-0.5 text-[12.5px] font-semibold" :class="badge.cls">{{ badge.text }}</span>
      <span v-if="i.people.length" class="flex -space-x-1.5 rtl:space-x-reverse max-sm:hidden"><CollabAvatar v-for="p in [i.owner, ...i.people]" :key="p?.id" :person="p" size="xs" /></span>
    </button>
  </div>
</template>
