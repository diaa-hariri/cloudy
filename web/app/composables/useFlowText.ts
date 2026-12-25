import type { FlowSprint } from '~/utils/types'

// Flow's dates and names in the interface language (D-206).
export function useFlowText() {
  const { t, locale } = useI18n()
  const moments = useMoments()
  const { say } = useWords()
  const { today, statusMap } = useFlow()
  const upper = (s: string) => s.charAt(0).toLocaleUpperCase(locale.value) + s.slice(1)
  const weekday = (d: string) => new Intl.DateTimeFormat(locale.value === 'ar' ? 'ar-u-nu-latn' : locale.value, { weekday: 'long' }).format(moments.parseDay(d))
  /** "Today", "Tomorrow", "Friday" within the coming week, then "Mon 4 Jan". */
  function day(d: string) {
    const n = daysBetween(today.value, d)
    if (Math.abs(n) <= 1) return upper(moments.daysFrom(n))
    return n > 1 && n < 7 ? upper(weekday(d)) : moments.day(d)
  }
  const sprint = (s: Pick<FlowSprint, 'number' | 'name' | 'i18n'>) => (s.name ? t('flow.sprint.named', { n: s.number, name: say(s, 'name') }) : t('flow.sprint.title', { n: s.number }))
  /** An administrator's name for it, otherwise Cloudy's own in this language. */
  const status = (id: string, name: string | null = null) => {
    const known = statusMap.value.get(id)
    if (known?.name || name) return known?.name ? say(known, 'name') : name!
    return FLOW_STATUSES.includes(id) ? t(`flow.statuses.${id}`) : t('flow.statuses.removed')
  }
  /** With whose it is: "Sprint 2 · Holidays · Tim", "Sprint 1 · From Sam". */
  const sprintOf = (s: FlowSprint) => [sprint(s), s.person?.name.split(' ')[0] ?? (s.by && t('flow.from', { name: s.by.name.split(' ')[0] }))].filter(Boolean).join(' · ')
  const range = (from: string, to: string) => new Intl.DateTimeFormat(locale.value === 'ar' ? 'ar-u-nu-latn' : locale.value, { day: 'numeric', month: 'short' }).formatRange(moments.parseDay(from), moments.parseDay(to))
  return { day, weekday: (d: string) => upper(weekday(d)), long: (d: string) => upper(moments.day(d, true)), within: (d: string) => moments.day(d, true), sprint, sprintOf, status, range }
}
