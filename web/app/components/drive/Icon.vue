<script setup lang="ts">
import { DEFAULT_FOLDER_TONE, fileKind, KIND_ICON, KIND_TINT, toneStyle, type Tone } from '~/utils/files'

// A file or folder on its design tint (prototype: 40 px tile, radius 10). Folders use their own colour.
const props = withDefaults(defineProps<{ node: { kind: string; name: string; content_type: string | null; shared?: boolean; color?: string | null }; size?: 'xs' | 'sm' | 'md' | 'lg' }>(), { size: 'md' })
const kind = computed(() => fileKind(props.node))
const tone = computed<Tone>(() => (kind.value === 'folder' ? ((props.node.color as Tone) || DEFAULT_FOLDER_TONE) : KIND_TINT[kind.value]))
const box = computed(() => ({ xs: 'size-[26px] rounded-[7px]', sm: 'size-8 rounded-lg', md: 'size-10 rounded-[10px]', lg: 'size-14 rounded-xl' })[props.size])
const icon = computed(() => (kind.value === 'folder' && props.node.shared ? 'i-lucide-folder-symlink' : KIND_ICON[kind.value]))
</script>

<template>
  <span class="grid shrink-0 place-items-center" :class="box" :style="toneStyle(tone)" aria-hidden="true">
    <UIcon :name="icon" :class="size === 'lg' ? 'size-7' : size === 'xs' ? 'size-3.5' : 'size-[18px]'" />
  </span>
</template>
