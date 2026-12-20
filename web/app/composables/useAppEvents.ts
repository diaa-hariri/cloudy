// Realtime changes of Basket, Agenda and Tempo (D-190): the shared socket (startRealtime) forwards
// basket_changed, agenda_changed and tempo_changed here; pages listen while they are mounted.
type Listener = (data: Record<string, unknown>) => void
const listeners = new Map<string, Set<Listener>>()

export function emitAppEvent(event: string, data: unknown) {
  for (const fn of listeners.get(event) ?? []) fn((data ?? {}) as Record<string, unknown>)
}

export function useAppEvent(event: 'basket_changed' | 'agenda_changed' | 'tempo_changed', fn: Listener) {
  onMounted(() => {
    if (!listeners.has(event)) listeners.set(event, new Set())
    listeners.get(event)!.add(fn)
  })
  onBeforeUnmount(() => listeners.get(event)?.delete(fn))
}
