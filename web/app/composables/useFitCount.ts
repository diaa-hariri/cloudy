// How many items of a given width fit in one row of an element (Explore's single-row previews). The
// element may appear later (after loading): it is observed whenever it is in the page.
export function useFitCount(el: Ref<HTMLElement | null | undefined>, itemWidth: MaybeRefOrGetter<number>, gap: MaybeRefOrGetter<number>) {
  const width = ref(0)
  let ro: ResizeObserver | null = null
  onMounted(() => {
    ro = new ResizeObserver((entries) => (width.value = entries[0]?.contentRect.width ?? 0))
    watch(el, (now, before) => {
      if (before) ro?.unobserve(before)
      if (now) {
        ro?.observe(now)
        width.value = now.clientWidth
      }
    }, { immediate: true, flush: 'post' })
  })
  onBeforeUnmount(() => ro?.disconnect())
  return computed(() => {
    const w = toValue(itemWidth)
    const g = toValue(gap)
    return width.value ? Math.max(1, Math.floor((width.value + g) / (w + g))) : 0
  })
}
