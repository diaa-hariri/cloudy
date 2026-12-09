// Hides the page's own scrollbar while a chronological gallery shows its timeline scrubber (`html.lens-scrubbed`,
// main.css). Counted, so overlapping galleries during a page transition never leave the page without one.
let users = 0
function apply() {
  document.documentElement.classList.toggle('lens-scrubbed', users > 0)
}
export function useScrubbedPage(active: Ref<boolean> | ComputedRef<boolean>) {
  let counted = false
  const set = (on: boolean) => {
    if (on === counted) return
    counted = on
    users += on ? 1 : -1
    apply()
  }
  onMounted(() => watch(active, set, { immediate: true }))
  onBeforeUnmount(() => set(false))
}
