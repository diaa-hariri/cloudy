// A media query as a reactive boolean (false until mounted).
export function useMediaQuery(query: string) {
  const matches = ref(false)
  let mq: MediaQueryList | null = null
  const update = () => (matches.value = !!mq?.matches)
  onMounted(() => {
    mq = window.matchMedia(query)
    update()
    mq.addEventListener('change', update)
  })
  onBeforeUnmount(() => mq?.removeEventListener('change', update))
  return matches
}
