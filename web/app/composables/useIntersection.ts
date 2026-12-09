// Calls `onVisible` whenever the element comes near the viewport (infinite lists).
export function useIntersection(target: Ref<HTMLElement | undefined>, onVisible: () => void, rootMargin = '400px') {
  let io: IntersectionObserver | null = null
  watch(
    target,
    (el) => {
      io?.disconnect()
      if (!el || !import.meta.client || !('IntersectionObserver' in window)) return
      io = new IntersectionObserver((entries) => entries.some((e) => e.isIntersecting) && onVisible(), { rootMargin })
      io.observe(el)
    },
    { immediate: true },
  )
  onBeforeUnmount(() => io?.disconnect())
}
