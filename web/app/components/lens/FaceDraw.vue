<script setup lang="ts">
// Drawing a face box over the photo: drag with a mouse, finger or pen. With the keyboard a box appears in
// the middle: arrow keys move it, Shift + arrows resize it, Enter confirms and Escape cancels. The box is
// reported relative to the photo (0..1), like the detector's boxes.
type Box = [number, number, number, number]
const props = defineProps<{ frame: { left: string; top: string; width: string; height: string } }>()
const emit = defineEmits<{ done: [box: Box]; cancel: [] }>()
const el = ref<HTMLElement>()
const box = ref<Box | null>(null)
let start: [number, number] | null = null
const clamp = (v: number) => Math.min(1, Math.max(0, v))
function point(e: PointerEvent): [number, number] {
  const r = el.value!.getBoundingClientRect()
  return [clamp((e.clientX - r.left) / r.width), clamp((e.clientY - r.top) / r.height)]
}
function down(e: PointerEvent) {
  if (e.button !== 0) return
  el.value!.setPointerCapture(e.pointerId)
  start = point(e)
  box.value = [start[0], start[1], start[0], start[1]]
}
function move(e: PointerEvent) {
  if (!start) return
  const [x, y] = point(e)
  box.value = [Math.min(start[0], x), Math.min(start[1], y), Math.max(start[0], x), Math.max(start[1], y)]
}
function up() {
  start = null
  const b = box.value
  if (b && (b[2] - b[0] < 0.02 || b[3] - b[1] < 0.02)) box.value = null // a click, not a box
}
function key(e: KeyboardEvent) {
  e.stopPropagation() // the viewer's own keys (next photo, close) wait until the box is done
  if (e.key === 'Escape') return emit('cancel')
  if (e.key === 'Enter') {
    if (box.value) emit('done', box.value)
    else box.value = [0.4, 0.35, 0.6, 0.6]
    return
  }
  const step = 0.01
  const d = { ArrowLeft: [-step, 0], ArrowRight: [step, 0], ArrowUp: [0, -step], ArrowDown: [0, step] }[e.key]
  if (!d) return
  e.preventDefault()
  // Box coordinates are physical (like the photo), so the arrows mean the same in right-to-left layouts.
  const b = box.value ?? [0.4, 0.35, 0.6, 0.6]
  if (e.shiftKey) box.value = [b[0], b[1], clamp(Math.max(b[0] + 0.02, b[2] + d[0]!)), clamp(Math.max(b[1] + 0.02, b[3] + d[1]!))]
  else {
    const dx = Math.min(Math.max(d[0]!, -b[0]), 1 - b[2])
    const dy = Math.min(Math.max(d[1]!, -b[1]), 1 - b[3])
    box.value = [b[0] + dx, b[1] + dy, b[2] + dx, b[3] + dy]
  }
}
onMounted(() => el.value?.focus())
const style = computed(() => {
  const b = box.value
  return b ? { left: `${b[0] * 100}%`, top: `${b[1] * 100}%`, width: `${(b[2] - b[0]) * 100}%`, height: `${(b[3] - b[1]) * 100}%` } : null
})
</script>

<template>
  <div
    ref="el"
    class="absolute z-10 cursor-crosshair touch-none outline-none select-none focus-visible:ring-2 focus-visible:ring-white/70"
    :style="props.frame"
    tabindex="0"
    role="application"
    :aria-label="$t('lens.faces.drawHint')"
    @pointerdown="down"
    @pointermove="move"
    @pointerup="up"
    @pointercancel="up"
    @keydown="key"
  >
    <div v-if="style" class="pointer-events-none absolute rounded-lg shadow-[0_0_0_9999px_rgb(0_0_0/0.45)] ring-2 ring-white" :style="style" />
    <div v-else class="pointer-events-none absolute inset-0 bg-black/25" />
    <div class="absolute inset-x-0 bottom-3 flex flex-wrap items-center justify-center gap-2 px-3" @pointerdown.stop>
      <p class="rounded-full bg-black/60 px-3 py-1.5 text-xs text-white" aria-live="polite">{{ box ? $t('lens.faces.drawConfirm') : $t('lens.faces.drawHint') }}</p>
      <UButton size="sm" color="neutral" variant="solid" @click="emit('cancel')">{{ $t('common.cancel') }}</UButton>
      <UButton size="sm" icon="i-lucide-check" :disabled="!box" @click="box && emit('done', box)">{{ $t('lens.faces.useBox') }}</UButton>
    </div>
  </div>
</template>
