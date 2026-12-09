<script setup lang="ts">
// Thumbnail size of the justified galleries (five steps; the choice is kept in this browser).
const density = useGalleryDensity()
const { t } = useI18n()
</script>

<template>
  <UPopover :content="{ align: 'end' }">
    <UButton icon="i-lucide-layout-grid" color="neutral" variant="outline" size="lg" square class="size-11 justify-center rounded-control" :aria-label="t('lens.density.label')" />
    <template #content>
      <div class="w-56 p-3">
        <p class="mb-2 text-xs font-medium text-(--ui-text-muted)">{{ t('lens.density.label') }}</p>
        <div class="flex items-center gap-2">
          <UButton icon="i-lucide-minus" size="xs" color="neutral" variant="ghost" :disabled="density.level.value <= 0" :aria-label="t('lens.density.smaller')" @click="density.level.value--" />
          <USlider v-model="density.level.value" :min="0" :max="density.steps - 1" :step="1" class="flex-1" :aria-label="t('lens.density.label')" />
          <UButton icon="i-lucide-plus" size="xs" color="neutral" variant="ghost" :disabled="density.level.value >= density.steps - 1" :aria-label="t('lens.density.larger')" @click="density.level.value++" />
        </div>
      </div>
    </template>
  </UPopover>
</template>
