<script setup lang="ts">
import type { LensAsset } from '~/utils/types'
import type { RangeMode } from '~/composables/useRangePreview'

// One item of a justified gallery: the picture in its own proportions, edge to edge (no card, border or
// padding), with the selection circle, favourite mark, stack count, Live Photo and video badges, and the
// hover preview. Corners are softened from tablet width up (design 10). Selected items shrink slightly
// inside their box, so the row does not move. A Shift range preview (useRangePreview) tints the items it
// would add with the Cloudy accent and a lighter check, and washes out the selected items it would remove;
// it changes no size, so nothing moves. The range's two ends carry an accent outline.
const props = withDefaults(
  defineProps<{ asset: LensAsset; width: number; height: number; selected: boolean; selecting: boolean; label: string; selectable?: boolean; preview?: RangeMode | null; endpoint?: boolean; priority?: 'high' | 'low' | 'auto'; hold?: boolean }>(),
  { selectable: true, preview: null, endpoint: false, priority: 'auto', hold: false },
)
const adding = computed(() => props.preview === 'add' && !props.selected)
const removing = computed(() => props.preview === 'remove' && props.selected)
const emit = defineEmits<{ open: []; toggle: [range: boolean] }>()

function onClick(e: MouseEvent) {
  if (props.selectable && (props.selecting || e.shiftKey || e.metaKey || e.ctrlKey)) emit('toggle', e.shiftKey)
  else emit('open')
}
</script>

<template>
  <!-- Shift + click must not extend the page's text selection. -->
  <div class="group/tile relative size-full" :data-asset-id="asset.id" @mousedown="(e: MouseEvent) => e.shiftKey && e.preventDefault()">
    <button
      type="button"
      class="block size-full overflow-clip bg-(--ui-bg-elevated) outline-none transition-[transform,border-radius] sm:rounded-lg duration-150 ease-out focus-visible:ring-2 focus-visible:ring-(--ui-primary) focus-visible:ring-offset-2 focus-visible:ring-offset-(--ui-bg)"
      :class="selected ? 'scale-[0.88] rounded-lg' : ''"
      :aria-label="label"
      :aria-pressed="selecting ? selected : undefined"
      @click="onClick"
    >
      <LensThumb :asset="asset" rounded="" :width="width" :priority="priority" :hold="hold" />
      <span v-if="selectable" class="pointer-events-none absolute inset-x-0 top-0 h-12 bg-linear-to-b from-black/35 to-transparent opacity-0 transition-opacity group-hover/tile:opacity-100" :class="selecting ? 'opacity-100' : ''" />
      <span
        v-if="selectable"
        class="pointer-events-none absolute inset-0 transition-opacity duration-100"
        :class="[removing ? 'bg-(--ui-bg)/55' : 'bg-(--cloudy-accent)/35', preview && (adding || removing || selected) ? 'opacity-100' : 'opacity-0']"
      />
      <span v-if="endpoint" class="pointer-events-none absolute inset-0 rounded-[inherit] ring-2 ring-(--cloudy-accent) ring-inset" />
      <LensHeart v-if="asset.favorite" filled class="pointer-events-none absolute bottom-1.5 start-1.5 size-4 text-white drop-shadow" />
      <slot />
    </button>
    <button
      v-if="selectable"
      type="button"
      class="absolute start-1.5 top-1.5 grid size-6 place-items-center rounded-full transition-opacity focus-visible:opacity-100 focus-visible:outline-2 focus-visible:outline-white"
      :class="[
        adding
          ? 'bg-(--cloudy-accent)/85 text-white ring-2 ring-white/90'
          : selected && !removing
            ? 'bg-(--ui-primary) text-white opacity-100'
            : 'bg-black/20 text-white ring-2 ring-white/90',
        selecting || selected ? 'opacity-100' : 'opacity-0 group-hover/tile:opacity-100',
      ]"
      :aria-label="$t('lens.selectItem', { name: label })"
      :aria-pressed="selected"
      @click.stop="emit('toggle', $event.shiftKey)"
    >
      <UIcon v-if="(selected && !removing) || adding" name="i-lucide-check" class="size-4" />
    </button>
  </div>
</template>
