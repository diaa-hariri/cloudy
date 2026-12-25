<script setup lang="ts">
import { useEventListener, useMutationObserver } from '@vueuse/core'

// The switcher between Home and the apps: a strip that scrolls sideways. Two and a half fit the sidebar, so the one cut
// at the edge says that there are more. Entries never shrink; with one or two they share the width.
const props = defineProps<{ items: { id: string; to: string; label: string; icon: string }[]; current: string }>()
const strip = useTemplateRef<HTMLElement>('strip')
// Every page has its own sidebar: the strip continues from where the last one was.
const place = useState('app-strip', () => 0)

function show(smooth: boolean) {
  const el = strip.value
  const on = el?.querySelector<HTMLElement>('[aria-current]')
  if (!el || !on) return
  const a = on.getBoundingClientRect()
  const b = el.getBoundingClientRect()
  el.scrollBy({ left: a.left + a.width / 2 - b.left - b.width / 2, behavior: smooth && !window.matchMedia('(prefers-reduced-motion: reduce)').matches ? 'smooth' : 'instant' })
}
onMounted(() => {
  const first = !place.value
  if (strip.value) strip.value.scrollLeft = place.value
  requestAnimationFrame(() => show(!first))
})
watch(() => [props.current, props.items.length], () => nextTick(() => show(true)))

// The page's direction can arrive after the strip, which then starts from the other side.
useMutationObserver(() => document.documentElement, () => requestAnimationFrame(() => show(false)), { attributeFilter: ['dir'] })

// A mouse wheel turns it sideways, until its end; a trackpad already does.
useEventListener(strip, 'wheel', (e: WheelEvent) => {
  const el = strip.value!
  if (e.ctrlKey || e.shiftKey || Math.abs(e.deltaX) >= Math.abs(e.deltaY)) return
  const before = el.scrollLeft
  el.scrollLeft += (e.deltaMode ? e.deltaY * 32 : e.deltaY) * (getComputedStyle(el).direction === 'rtl' ? -1 : 1)
  if (el.scrollLeft !== before) e.preventDefault()
}, { passive: false })

// Reached with the keyboard, an entry is shown whole.
useEventListener(strip, 'focusin', (e) => { if ((e.target as HTMLElement).matches(':focus-visible')) requestAnimationFrame(() => (e.target as HTMLElement).scrollIntoView({ block: 'nearest', inline: 'nearest' })) })

// Dragged with the mouse. What was a drag does not open the app it ends on.
let from: { x: number; left: number } | null = null
const dragging = ref(false)
useEventListener(strip, 'pointerdown', (e: PointerEvent) => { if (e.pointerType === 'mouse' && e.button === 0) from = { x: e.clientX, left: strip.value!.scrollLeft } })
useEventListener(window, 'pointermove', (e: PointerEvent) => {
  if (!from) return
  if (Math.abs(e.clientX - from.x) > 5) dragging.value = true
  if (dragging.value) strip.value!.scrollLeft = from.left - (e.clientX - from.x)
})
useEventListener(window, ['pointerup', 'pointercancel'], () => {
  from = null
  setTimeout(() => (dragging.value = false)) // after the click that ends the drag
})
useEventListener(strip, 'click', (e: MouseEvent) => { if (dragging.value) { e.preventDefault(); e.stopPropagation() } }, { capture: true })
</script>

<template>
  <nav ref="strip" class="strip flex shrink-0 select-none gap-1 overflow-x-auto overscroll-x-contain rounded-[18px] bg-(--ui-bg-elevated) p-1" :class="dragging ? 'cursor-grabbing' : ''" :aria-label="$t('shell.spaces')" @scroll.passive="place = strip!.scrollLeft" @dragstart.prevent>
    <NuxtLink
      v-for="s in items"
      :key="s.id"
      :to="s.to"
      class="flex min-h-20 flex-[1_0_92px] flex-col items-center justify-center gap-1.5 rounded-[14px] px-1 py-2 text-[12.5px] font-medium transition-colors focus-visible:-outline-offset-2"
      :class="[current === s.id ? 'bg-(--ui-bg) text-(--ui-text-highlighted) shadow-sm' : 'text-(--ui-text-muted) hover:text-(--ui-text-highlighted)', dragging ? 'pointer-events-none' : '']"
      :aria-current="current === s.id ? 'page' : undefined"
    >
      <img :src="s.icon" alt="" width="44" height="44" class="size-11 shrink-0" draggable="false">
      <span class="max-w-full truncate">{{ s.label }}</span>
    </NuxtLink>
  </nav>
</template>

<style scoped>
.strip { scrollbar-width: none; }
.strip::-webkit-scrollbar { display: none; }
</style>
