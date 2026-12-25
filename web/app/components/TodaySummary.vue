<script setup lang="ts">
import type { AgendaEvent, BasketList, FlowSummary, TempoItem } from '~/utils/types'

// Home's "Today" (D-190, design 04-accueil): one line per new app the account can use and that is on —
// the next appointment, what is due or late, what is left to buy. Nothing when none of them is usable, so a
// Lens and Drive home stays as it was. Each line opens its app.
const { t } = useI18n()
const { say } = useWords()
const { session } = useSession()
const api = useApi()
const moments = useMoments()
const usable = (id: 'basket' | 'agenda' | 'tempo' | 'flow') => !!session.value?.apps[id] && session.value?.app_states?.[id] !== false
const lines = ref<{ app: 'basket' | 'agenda' | 'tempo' | 'flow'; text: string; to: string; alert?: boolean }[] | null>(null)

async function load() {
  const [ag, tp, bk, fl] = await Promise.allSettled([
    usable('agenda') ? api.get<{ events: AgendaEvent[] }>('/agenda/upcoming?limit=10') : Promise.resolve(null),
    usable('tempo') ? api.get<{ items: TempoItem[] }>('/tempo/items') : Promise.resolve(null),
    usable('basket') ? api.get<{ lists: BasketList[] }>('/basket/lists') : Promise.resolve(null),
    usable('flow') ? api.get<FlowSummary>(`/flow/summary?day=${isoDay(new Date())}`) : Promise.resolve(null),
  ])
  const out: NonNullable<typeof lines.value> = []
  if (usable('agenda') && ag.status === 'fulfilled' && ag.value) {
    const today = isoDay(new Date())
    const todays = ag.value.events.filter((e) => (e.all_day ? e.start_date! <= today && today <= e.end_date! : isoDay(new Date(e.start_at)) === today))
    const next = ag.value.events.find((e) => !e.all_day && new Date(e.start_at) > new Date())
    out.push({
      app: 'agenda',
      text: todays.length
        ? t('today.agendaToday', { count: todays.length, next: next && isoDay(new Date(next.start_at)) === today ? t('today.agendaNext', { title: say(next, 'title'), time: moments.time(toLocal(next.start_at)) }) : '' }, todays.length).trim()
        : next ? t('today.agendaLater', { title: say(next, 'title'), when: moments.instant(next.start_at) }) : t('today.agendaNone'),
      to: `/agenda${next ? `?event=${next.id}` : ''}`,
    })
  }
  if (usable('tempo') && tp.status === 'fulfilled' && tp.value) {
    const open = tp.value.items.filter((i) => !i.finished && i.days_left !== null)
    const late = open.filter((i) => i.days_left! < 0).length
    const dueToday = open.filter((i) => i.days_left === 0).length
    const week = open.filter((i) => i.days_left! > 0 && i.days_left! <= 7).length
    out.push({
      app: 'tempo',
      alert: late > 0,
      text: [late ? t('tempo.lateCount', { count: late }, late) : '', dueToday ? t('today.tempoToday', { count: dueToday }, dueToday) : '', week ? t('tempo.weekCount', { count: week }, week) : '']
        .filter(Boolean).join(' · ') || t('tempo.allClear'),
      to: late ? '/tempo?filter=late' : '/tempo',
    })
  }
  if (usable('basket') && bk.status === 'fulfilled' && bk.value) {
    const withItems = bk.value.lists.filter((l) => l.remaining > 0)
    const shopping = bk.value.lists.find((l) => l.shopping?.person && l.shopping.person.id !== session.value?.user.id)
    out.push({
      app: 'basket',
      text: shopping
        ? t('basket.isShopping', { name: shopping.shopping!.person!.name.split(' ')[0] })
        : withItems.length === 1 ? t('today.basketOne', { count: withItems[0]!.remaining, list: say(withItems[0]!, 'name') }, withItems[0]!.remaining)
          : withItems.length ? t('today.basketMany', { count: withItems.reduce((n, l) => n + l.remaining, 0), lists: withItems.length }, withItems.reduce((n, l) => n + l.remaining, 0))
            : t('today.basketNone'),
      to: shopping ? `/basket?list=${shopping.id}` : withItems[0] ? `/basket?list=${withItems[0].id}` : '/basket',
    })
  }
  if (usable('flow') && fl.status === 'fulfilled' && fl.value) {
    const { open, done, earlier } = fl.value
    out.push({
      app: 'flow',
      text: [open ? t('today.flowOpen', { count: open }, open) : done ? t('today.flowDone') : '', earlier ? t('flow.earlier', { count: earlier }, earlier) : ''].filter(Boolean).join(' · ') || t('flow.nothingToday'),
      to: '/flow',
    })
  }
  lines.value = out
}
// Wall-clock "YYYY-MM-DDTHH:MM" of an instant on this device.
function toLocal(iso: string) {
  const d = new Date(iso)
  return `${isoDay(d)}T${String(d.getHours()).padStart(2, '0')}:${String(d.getMinutes()).padStart(2, '0')}`
}
const any = computed(() => usable('agenda') || usable('tempo') || usable('basket') || usable('flow'))
watch(any, (v) => v && load(), { immediate: true })
const ORDER = ['agenda', 'tempo', 'flow', 'basket'] as const
const sorted = computed(() => [...(lines.value || [])].sort((a, b) => ORDER.indexOf(a.app) - ORDER.indexOf(b.app)))
</script>

<template>
  <section v-if="any" class="rounded-[22px] border border-(--ui-border) bg-(--ui-bg) p-5" aria-labelledby="home-today">
    <h2 id="home-today" class="mb-3 font-title text-xl font-semibold tracking-[-0.02em] text-(--ui-text-highlighted)">{{ $t('today.title') }}</h2>
    <ul v-if="lines" class="flex flex-col">
      <li v-for="l in sorted" :key="l.app" :data-app="l.app">
        <NuxtLink :to="l.to" class="-mx-2 flex min-h-14 items-center gap-3 rounded-2xl px-2 hover:bg-(--ui-bg-elevated)">
          <img :src="`/brand/${l.app}-small.svg`" alt="" width="36" height="36" class="size-9 shrink-0">
          <span class="min-w-0 flex-1">
            <span class="block text-[13px] font-semibold text-(--ui-text-muted)">{{ $t(`apps.${l.app}.name`) }}</span>
            <span class="block truncate text-[15px]" :class="l.alert ? 'font-medium text-(--fg-err)' : 'text-(--ui-text-highlighted)'">{{ l.text }}</span>
          </span>
          <UIcon name="i-lucide-chevron-right" class="size-5 shrink-0 text-(--ui-text-dimmed) rtl:rotate-180" />
        </NuxtLink>
      </li>
    </ul>
    <div v-else class="flex flex-col gap-2" role="status" :aria-label="$t('common.loading')"><USkeleton v-for="n in 2" :key="n" class="h-12 rounded-2xl" /></div>
  </section>
</template>
