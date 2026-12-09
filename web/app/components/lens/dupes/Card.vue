<script setup lang="ts">
import type { DupField } from '~/composables/useDupFields'
import type { LensDupItem } from '~/utils/types'

// One copy in duplicate review: a large preview, its Keep / Trash choice, why it is recommended, and the
// metadata rows of the group (differences marked). The number matches its keyboard shortcut.
const props = defineProps<{
  item: LensDupItem
  index: number
  keep: boolean
  fields: DupField[]
  different: Set<string>
  showAll: boolean
  level: 'duplicate' | 'similar'
}>()
const emit = defineEmits<{ toggle: []; set: [keep: boolean]; compare: []; open: [] }>()
const { t } = useI18n()
const f = useFormat()
const { extraTags } = useDupFields()

const rows = computed(() =>
  props.fields.filter((x) => props.showAll || x.always || props.different.has(x.key)),
)
const tags = computed(() => extraTags(props.item))
const reasonText = computed(() => props.item.reasons.map((r) => t(`lens.dupes.reason.${r}`)))
const ratio = computed(() => (props.item.width && props.item.height ? `${props.item.width} / ${props.item.height}` : '4 / 3'))
</script>

<template>
  <article
    class="flex min-w-0 flex-col overflow-hidden rounded-xl bg-(--ui-bg) ring-1 transition-[box-shadow,background-color] duration-150"
    :class="keep ? 'ring-(--ui-success)/60 shadow-[0_0_0_1px_var(--ui-success)]' : 'ring-(--ui-error)/50'"
    :aria-label="$t('lens.dupes.itemLabel', { n: index + 1, name: item.filename })"
  >
    <div class="relative bg-[repeating-conic-gradient(var(--ui-bg-elevated)_0_25%,var(--ui-bg-muted)_0_50%)] bg-[length:16px_16px]">
      <button
        type="button"
        class="group relative block w-full cursor-zoom-in outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-(--ui-primary)"
        :aria-label="$t('lens.dupes.compareThis', { name: item.filename })"
        @click="emit('compare')"
      >
        <span class="mx-auto block max-h-[52vh] w-full" :style="{ aspectRatio: ratio }">
          <img
            v-if="item.preview || item.thumb"
            :src="item.preview || item.thumb || undefined"
            :alt="item.filename"
            loading="lazy"
            decoding="async"
            draggable="false"
            class="size-full object-contain transition-opacity"
            :class="keep ? '' : 'opacity-60 grayscale-[35%]'"
          >
          <span v-else class="grid size-full place-items-center text-(--ui-text-dimmed)"><UIcon name="i-lucide-image-off" class="size-8" /></span>
        </span>
        <span class="absolute end-2 bottom-2 grid size-8 place-items-center rounded-full bg-black/45 text-white opacity-0 backdrop-blur-sm transition-opacity group-hover:opacity-100 group-focus-visible:opacity-100">
          <UIcon name="i-lucide-maximize-2" class="size-4" />
        </span>
      </button>
      <span class="pointer-events-none absolute start-2 top-2 grid size-6 place-items-center rounded-md bg-black/55 text-xs font-semibold tabular-nums text-white backdrop-blur-sm">{{ index + 1 }}</span>
      <span v-if="item.kind === 'video'" class="pointer-events-none absolute start-10 top-2 flex items-center gap-1 rounded-md bg-black/55 px-1.5 py-0.5 text-[11px] font-medium text-white"><UIcon name="i-lucide-play" class="size-3 fill-white" />{{ $t('lens.video') }}</span>
      <span v-else-if="item.live" class="pointer-events-none absolute start-10 top-2 rounded-md bg-black/55 px-1.5 py-0.5 text-[10px] font-semibold uppercase tracking-wide text-white">{{ $t('lens.viewer.liveShort') }}</span>
      <LensHeart v-if="item.favorite" filled class="pointer-events-none absolute start-2 bottom-2 size-5 text-white drop-shadow" />
      <span v-if="item.stack" class="pointer-events-none absolute end-2 top-2 flex items-center gap-1 rounded-md bg-black/55 px-1.5 py-0.5 text-[11px] font-medium text-white"><UIcon name="i-lucide-layers" class="size-3" />{{ item.stack.count }}</span>
    </div>

    <div class="flex flex-wrap items-center gap-2 border-b border-(--ui-border) px-3 py-2.5">
      <div class="inline-flex rounded-lg bg-(--ui-bg-elevated) p-0.5" role="radiogroup" :aria-label="$t('lens.dupes.decisionFor', { name: item.filename })">
        <button
          type="button"
          role="radio"
          :aria-checked="keep"
          class="flex items-center gap-1.5 rounded-md px-2.5 py-1 text-sm font-medium transition-colors outline-none focus-visible:ring-2 focus-visible:ring-(--ui-primary)"
          :class="keep ? 'bg-(--ui-success) text-white shadow-sm' : 'text-(--ui-text-muted) hover:text-(--ui-text)'"
          @click="emit('set', true)"
        >
          <UIcon name="i-lucide-circle-check" class="size-4" />{{ $t('lens.dupes.keep') }}
        </button>
        <button
          type="button"
          role="radio"
          :aria-checked="!keep"
          class="flex items-center gap-1.5 rounded-md px-2.5 py-1 text-sm font-medium transition-colors outline-none focus-visible:ring-2 focus-visible:ring-(--ui-primary)"
          :class="!keep ? 'bg-(--ui-error) text-white shadow-sm' : 'text-(--ui-text-muted) hover:text-(--ui-text)'"
          @click="emit('set', false)"
        >
          <UIcon name="i-lucide-trash-2" class="size-4" />{{ $t('lens.dupes.trash') }}
        </button>
      </div>
      <UTooltip v-if="item.recommended && level === 'duplicate'" :text="reasonText.join(' · ')">
        <UBadge color="primary" variant="soft" icon="i-lucide-badge-check" class="cursor-default">{{ $t('lens.dupes.recommended') }}</UBadge>
      </UTooltip>
      <UButton size="xs" color="neutral" variant="ghost" icon="i-lucide-expand" class="ms-auto" :aria-label="$t('lens.dupes.openViewer', { name: item.filename })" @click="emit('open')" />
    </div>

    <p v-if="item.recommended && level === 'duplicate'" class="border-b border-(--ui-border) bg-(--ui-primary)/5 px-3 py-2 text-xs text-(--ui-text-toned)">
      <span class="font-medium text-(--ui-text-highlighted)">{{ $t('lens.dupes.whyTitle') }}</span>
      {{ reasonText.join(' · ') }}
    </p>

    <dl class="divide-y divide-(--ui-border) text-xs">
      <div
        v-for="row in rows"
        :key="row.key"
        class="grid grid-cols-[1rem_minmax(5.5rem,7rem)_1fr] items-start gap-x-2 px-3 py-1.5"
        :class="different.has(row.key) && row.key !== 'match' ? 'bg-(--ui-warning)/8 shadow-[inset_3px_0_0_var(--ui-warning)] rtl:shadow-[inset_-3px_0_0_var(--ui-warning)]' : ''"
      >
        <UIcon :name="row.icon" class="mt-0.5 size-3.5 text-(--ui-text-dimmed)" aria-hidden="true" />
        <dt class="text-(--ui-text-muted)">
          {{ row.label }}
          <span v-if="different.has(row.key) && row.key !== 'match'" class="sr-only">({{ $t('lens.dupes.differs') }})</span>
        </dt>
        <dd class="min-w-0 break-words text-(--ui-text-highlighted)" :class="row.key === 'sha256' ? 'font-mono text-[11px]' : ''" :title="row.key === 'sha256' ? item.sha256 || '' : undefined">{{ row.value(item) }}</dd>
      </div>
    </dl>
    <details v-if="showAll && tags.length" class="border-t border-(--ui-border) px-3 py-2 text-xs">
      <summary class="cursor-pointer text-(--ui-text-muted)">{{ $t('lens.dupes.allTags', { count: tags.length }) }}</summary>
      <dl class="mt-2 grid grid-cols-[minmax(6rem,8rem)_1fr] gap-x-2 gap-y-1">
        <template v-for="[k, v] in tags" :key="k">
          <dt class="font-mono text-[11px] text-(--ui-text-muted)">{{ k }}</dt>
          <dd class="min-w-0 break-words">{{ v }}</dd>
        </template>
      </dl>
    </details>
    <p class="mt-auto border-t border-(--ui-border) px-3 py-2 text-xs" :class="keep ? 'text-(--ui-text-muted)' : 'text-(--ui-error)'">
      {{ keep ? $t('lens.dupes.willKeep') : item.frees ? $t('lens.dupes.willTrashFrees', { size: f.bytes(item.frees) }) : $t('lens.dupes.willTrash') }}
    </p>
  </article>
</template>
