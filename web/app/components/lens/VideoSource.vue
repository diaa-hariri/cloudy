<script setup lang="ts">
import type { LensVideoSource, VideoSourceChoice } from '~/utils/types'

// Details of a video: where it comes from, how sure that is and why, and the person's correction (D-217).
const props = defineProps<{ asset: string; source: LensVideoSource | null }>()
const { t } = useI18n()
const { label, answer, items } = useVideoSource()
const now = ref(props.source)
watch(() => [props.asset, props.source] as const, () => (now.value = props.source))
const busy = ref(false)
async function choose(source: VideoSourceChoice | null) {
  busy.value = true
  const id = props.asset
  const got = await answer([id], source)
  if (got?.[id] && id === props.asset) now.value = got[id]!
  busy.value = false
}
const how = computed(() => {
  const s = now.value
  if (!s) return t('lens.source.notYet')
  if (s.by === 'person') return t('lens.source.byYou')
  if (!s.origin && s.level === 'unknown') return t('lens.source.cannotTell')
  return [t(`lens.source.levels.${s.level}`), ...s.why.slice(0, 2).map((w) => t(`lens.source.why.${w}`))].join(' · ')
})
</script>

<template>
  <div class="flex gap-3" data-testid="video-source">
    <UIcon name="i-lucide-map-pinned" class="mt-0.5 size-4 shrink-0 text-(--ui-text-muted)" />
    <div class="min-w-0 flex-1">
      <dt class="text-xs text-(--ui-text-muted)">{{ $t('lens.source.title') }}</dt>
      <dd class="text-(--ui-text-highlighted)">{{ now ? label(now) : $t('lens.source.names.unknown') }}</dd>
      <dd v-if="now?.origin && now.via && now.via !== now.origin" class="text-xs text-(--ui-text-muted)">{{ $t('lens.source.via', { app: $t(`lens.source.names.${now.via}`) }) }}</dd>
      <dd class="text-xs text-(--ui-text-muted)">{{ how }}</dd>
    </div>
    <UDropdownMenu :items="items(now, choose)" :content="{ align: 'end' }">
      <UButton size="xs" color="neutral" variant="ghost" icon="i-lucide-pencil" :loading="busy" :aria-label="$t('lens.source.change')" />
    </UDropdownMenu>
  </div>
</template>
