// The height left on screen below an element, for a panel that opens under it and must stay entirely visible.
// Measured against the visual viewport, so Safari's collapsing toolbars, browser zoom and the on-screen keyboard
// count; kept up to date while `active` (resizes, zoom, scrolling).
export function useSpaceBelow(anchor: Ref<HTMLElement | null | undefined>, active: Ref<boolean>, margin = 12) {
  const space = ref<number | null>(null)
  let frame = 0
  function measure() {
    cancelAnimationFrame(frame)
    frame = requestAnimationFrame(() => {
      const el = anchor.value
      if (!el) return
      const vv = window.visualViewport
      const bottom = vv ? vv.offsetTop + vv.height : window.innerHeight
      space.value = Math.max(0, Math.floor(bottom - el.getBoundingClientRect().bottom - margin))
    })
  }
  function listen(on: boolean) {
    const method = on ? 'addEventListener' : 'removeEventListener'
    window[method]('resize', measure)
    window[method]('scroll', measure, { capture: true, passive: true } as AddEventListenerOptions)
    window.visualViewport?.[method]('resize', measure)
    window.visualViewport?.[method]('scroll', measure)
  }
  onMounted(() => {
    watch(active, (on, was) => {
      if (on) measure()
      if (on !== !!was) listen(on)
    }, { immediate: true, flush: 'post' })
  })
  onBeforeUnmount(() => {
    cancelAnimationFrame(frame)
    if (active.value) listen(false)
  })
  return space
}
