import type { Ref } from 'vue'

// Shift range selection with a live preview, as in Immich's timeline: once an item is selected (the
// anchor), holding Shift previews every item between the anchor and the item under the pointer (or the
// focused item) in the gallery's own order; Shift + click confirms it, releasing Shift, Escape, leaving
// the window or the gallery cancels it. The preview is view state only: it never changes the selection.
//
// `rank` gives an item's position in the gallery's logical order (undefined when it is not loaded). It is
// read only while a preview is shown, so a gallery may build it lazily. If the item under the pointer is
// already selected, the range will be cleared instead of added (Immich's rule), and the preview says so.
export type RangeMode = 'add' | 'remove'
export interface RangePreview {
  state: (id: string) => RangeMode | null
  endpoint: (id: string) => boolean
  mode: Readonly<Ref<RangeMode | null>>
  active: Readonly<Ref<boolean>>
  cancel: () => void
}

const TILE = '[data-asset-id]'

export function useRangePreview(opts: {
  selected: Ref<Set<string>>
  anchor: Ref<string | null>
  rank: (id: string) => number | undefined
  enabled?: () => boolean
}): RangePreview {
  const shift = ref(false)
  const hover = ref<string | null>(null)
  // Escape cancels the preview until Shift is pressed again.
  const suppressed = ref(false)

  const active = computed(
    () =>
      shift.value &&
      !suppressed.value &&
      !!opts.anchor.value &&
      !!hover.value &&
      opts.selected.value.size > 0 &&
      (opts.enabled?.() ?? true),
  )
  const bounds = computed<[number, number] | null>(() => {
    if (!active.value) return null
    const a = opts.rank(opts.anchor.value!)
    const b = opts.rank(hover.value!)
    if (a === undefined || b === undefined) return null
    return a <= b ? [a, b] : [b, a]
  })
  const mode = computed<RangeMode | null>(() => (bounds.value ? (opts.selected.value.has(hover.value!) ? 'remove' : 'add') : null))

  function state(id: string): RangeMode | null {
    const b = bounds.value
    if (!b) return null
    const r = opts.rank(id)
    return r !== undefined && r >= b[0] && r <= b[1] ? mode.value : null
  }
  const endpoint = (id: string) => !!bounds.value && (id === opts.anchor.value || id === hover.value)
  const cancel = () => (suppressed.value = true)

  const itemAt = (el: EventTarget | Element | null) =>
    el instanceof Element ? ((el.closest(TILE) as HTMLElement | null)?.dataset.assetId ?? null) : null

  // The last pointer position, to find the item under a still pointer while the gallery scrolls.
  let px = -1
  let py = -1
  let frame = 0
  function onPointer(e: PointerEvent) {
    px = e.clientX
    py = e.clientY
    if (shift.value !== e.shiftKey) shift.value = e.shiftKey // Shift pressed or released outside the page
    if (e.type !== 'pointerover') return
    const id = itemAt(e.target)
    if (id) hover.value = id
    else if (!(e.target instanceof Element && e.target.closest('[data-gallery]'))) hover.value = null // off the gallery
  }
  function onScroll() {
    if (!shift.value || px < 0 || frame) return
    frame = requestAnimationFrame(() => {
      frame = 0
      const id = itemAt(document.elementFromPoint(px, py))
      if (id) hover.value = id
    })
  }
  function onKey(e: KeyboardEvent) {
    if (e.key === 'Shift') {
      if (e.type === 'keydown' && !e.repeat) suppressed.value = false
      shift.value = e.type === 'keydown'
    } else if (e.type === 'keydown' && e.key === 'Escape' && active.value && bounds.value) {
      // Escape ends the preview only; a second Escape clears the selection as before.
      suppressed.value = true
      e.preventDefault()
    }
  }
  function onFocus(e: FocusEvent) {
    const id = itemAt(e.target)
    if (id) hover.value = id // keyboard: the focused item is the end of the range
  }
  function reset() {
    shift.value = false
    hover.value = null
  }
  function onVisibility() {
    if (document.visibilityState !== 'visible') reset()
  }
  onMounted(() => {
    window.addEventListener('keydown', onKey, true)
    window.addEventListener('keyup', onKey, true)
    window.addEventListener('pointerover', onPointer, { passive: true })
    window.addEventListener('pointermove', onPointer, { passive: true })
    window.addEventListener('scroll', onScroll, { passive: true, capture: true })
    window.addEventListener('focusin', onFocus)
    window.addEventListener('blur', reset)
    document.addEventListener('visibilitychange', onVisibility)
  })
  onBeforeUnmount(() => {
    window.removeEventListener('keydown', onKey, true)
    window.removeEventListener('keyup', onKey, true)
    window.removeEventListener('pointerover', onPointer)
    window.removeEventListener('pointermove', onPointer)
    window.removeEventListener('scroll', onScroll, true)
    window.removeEventListener('focusin', onFocus)
    window.removeEventListener('blur', reset)
    document.removeEventListener('visibilitychange', onVisibility)
    cancelAnimationFrame(frame)
  })

  return { state, endpoint, mode, active: computed(() => !!bounds.value), cancel }
}
