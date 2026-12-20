<script setup lang="ts">
import type { DriveNode } from '~/utils/types'
import { DEFAULT_FOLDER_TONE, fileKind, KIND_ICON, KIND_TINT, toneStyle, type Tone } from '~/utils/files'

// The preview area of a Drive card (design 40/41): a photo or video frame when the server made one, a
// folder on its colour, a sheet for spreadsheets, a page for other documents, otherwise the kind's icon.
const props = defineProps<{ node: DriveNode }>()
const kind = computed(() => fileKind(props.node))
const tone = computed<Tone>(() => (kind.value === 'folder' ? (props.node.color as Tone) || DEFAULT_FOLDER_TONE : KIND_TINT[kind.value]))
const page = computed(() => ['pdf', 'document', 'text', 'code', 'slides'].includes(kind.value))
</script>

<template>
  <div
    class="relative grid h-[132px] place-items-center overflow-hidden rounded-[14px]"
    :style="kind === 'folder' ? { background: toneStyle(tone).background } : { background: 'var(--ui-bg-elevated)' }"
    aria-hidden="true"
  >
    <img v-if="node.thumb" :src="node.thumb" alt="" loading="lazy" decoding="async" class="size-full object-cover" draggable="false">
    <UIcon v-else-if="kind === 'folder'" name="i-lucide-folder" class="size-10" :style="{ color: toneStyle(tone).color }" />
    <div v-else-if="kind === 'sheet'" class="absolute inset-x-[16%] bottom-0 top-3 overflow-hidden rounded-t-md bg-white shadow-sm dark:bg-[#e9ebf2]">
      <div class="h-3.5 bg-(--tint-ok)" />
      <div class="grid h-full grid-cols-4 [background-image:linear-gradient(#d9dce6_1px,transparent_1px)] [background-size:100%_16px]">
        <span v-for="i in 4" :key="i" class="border-e border-[#d9dce6]" />
      </div>
    </div>
    <div v-else-if="page" class="absolute inset-x-[22%] bottom-0 top-4 rounded-t-md bg-white px-3 pt-3 shadow-sm dark:bg-[#e9ebf2]">
      <span class="block h-1.5 w-3/5 rounded-full" :style="{ background: toneStyle(tone).color }" />
      <span v-for="w in ['92%', '84%', '90%', '60%', '88%', '74%']" :key="w" class="mt-2 block h-1 rounded-full bg-[#d9dce6]" :style="{ width: w }" />
    </div>
    <span v-else class="grid size-14 place-items-center rounded-2xl" :style="toneStyle(tone)"><UIcon :name="KIND_ICON[kind]" class="size-7" /></span>
  </div>
</template>
