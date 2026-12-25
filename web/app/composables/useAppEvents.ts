// Realtime changes of Basket, Agenda, Tempo (D-190) and Flow (D-206): the shared socket (startRealtime) forwards
// their *_changed events here; pages listen while they are mounted.
type Listener = (data: Record<string, unknown>) => void
const listeners = new Map<string, Set<Listener>>()

export function emitAppEvent(event: string, data: unknown) {
  for (const fn of listeners.get(event) ?? []) fn((data ?? {}) as Record<string, unknown>)
}

export function useAppEvent(event: 'basket_changed' | 'agenda_changed' | 'tempo_changed' | 'flow_changed', fn: Listener) {
  onMounted(() => {
    if (!listeners.has(event)) listeners.set(event, new Set())
    listeners.get(event)!.add(fn)
  })
  onBeforeUnmount(() => listeners.get(event)?.delete(fn))
}

/** Reads again what changed while the live connection was not there yet, or was lost. */
export function useCatchUp(fn: () => void) {
  watch(useNotifications().live, (on) => on && fn())
}
