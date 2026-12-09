// How many Lens media viewers are open. A chronological gallery's scrubber is removed while any is open:
// it belongs to the gallery, so it must not be seen, focused, read or used over a photo or video.
export function useLensViewers() {
  return useState<number>('lens-viewers', () => 0)
}

// For the viewer itself: counted from mount to unmount.
export function useLensViewerOpen() {
  const viewers = useLensViewers()
  onMounted(() => viewers.value++)
  onBeforeUnmount(() => (viewers.value = Math.max(0, viewers.value - 1)))
}
