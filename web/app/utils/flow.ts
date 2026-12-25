import type { FlowColor, FlowSprint, FlowTask, Person } from '~/utils/types'

// Flow's rules shared by its screens (D-206). Days are "2026-12-24" values, compared as text.
export const FLOW_COLORS: FlowColor[] = ['orange', 'blue', 'violet', 'teal', 'yellow', 'pink', 'cyan', 'slate']
/** Statuses Cloudy names itself. */
export const FLOW_STATUSES = ['todo', 'doing', 'waiting', 'hold', 'blocked', 'done']
export const flowColor = (c: string | null | undefined) => `var(--flow-${c || 'slate'})`

const DAY = 86_400_000
const utc = (d: string) => Date.UTC(+d.slice(0, 4), +d.slice(5, 7) - 1, +d.slice(8, 10))
export const addDays = (d: string, n: number) => new Date(utc(d) + n * DAY).toISOString().slice(0, 10)
export const daysBetween = (from: string, to: string) => Math.round((utc(to) - utc(from)) / DAY)

/** Does this person do the task? For a sprint: does the person it is for? */
export const doneByMe = (t: FlowTask) => (t.assignees.length ? t.assignees.some((p) => p.me) : t.mine)
export const doneBy = (t: FlowTask, person: { id: string } | null) => (person ? t.assignees.some((p) => p.id === person.id) : doneByMe(t))
/** The date that brings a task into My Day: a member's other project tasks are there only when put in by hand. */
export const myDate = (t: FlowTask) => (t.mine || t.assignees.some((p) => p.me) ? t.scheduled_on : null)
/** My Day: dated today, or put there by hand for today. */
export const inDay = (t: FlowTask, today: string) => myDate(t) === today || t.day_on === today
/** Left from earlier days: late, or undated and in an earlier My Day. */
const isLeft = (t: FlowTask, today: string) => !inDay(t, today) && ((myDate(t) ?? t.day_on) || today) < today
export const fromEarlier = (t: FlowTask, today: string) => !t.done_at && isLeft(t, today)
/** What My Day counts: the tasks of the day still to do, and those completed today, left from earlier days included. */
export const ofDay = (t: FlowTask, today: string) =>
  t.done_at ? (inDay(t, today) || isLeft(t, today)) && isoDay(new Date(t.done_at)) === today : inDay(t, today)
export const byDate = (a: FlowTask, b: FlowTask) =>
  (a.scheduled_on || '9').localeCompare(b.scheduled_on || '9') || b.priority - a.priority || a.created_at.localeCompare(b.created_at)

/** Where a sprint stands: elapsed time against finished work, in percent. */
export function sprintProgress(s: FlowSprint, tasks: Iterable<FlowTask>, today: string) {
  let total = 0
  let done = 0
  for (const t of tasks) {
    if (t.sprint !== s.id || (t.deleted && !t.done_at)) continue
    total++
    if (t.done_at) done++
  }
  const days = daysBetween(s.starts_on, s.ends_on) + 1
  const day = Math.min(days, Math.max(0, daysBetween(s.starts_on, today) + 1))
  const time = Math.round((day / days) * 100)
  const work = total ? Math.round((done / total) * 100) : 0
  const pace = !total ? 'empty' : work - time >= 8 ? 'ahead' : work - time <= -12 ? 'behind' : 'steady'
  return { total, done, days, day, time, work, left: Math.max(0, daysBetween(today, s.ends_on)), pace } as const
}

/** First names are enough among family; the whole name where two people share one. */
export function shortName(p: Person, among: Person[]) {
  const first = (x: Person) => x.name.split(' ')[0]
  return (among.filter((x) => first(x) === first(p)).length > 1 ? p.name : first(p)) || p.initials
}
