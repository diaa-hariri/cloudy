<script setup lang="ts">
// Above the group list: which groups to show, select all, and what to do with the selected groups.
defineProps<{ allSelected: boolean; selected: number; counts: { open: number; skipped: number }; level: 'duplicate' | 'similar' }>()
const filter = defineModel<'all' | 'open' | 'skipped'>('filter', { required: true })
const emit = defineEmits<{ toggleAll: []; bulk: [mode: 'recommended' | 'keep_all' | 'dismiss'] }>()
const { t } = useI18n()
</script>

<template>
  <div class="space-y-2 border-b border-(--ui-border) p-2">
    <USelect
      v-model="filter"
      size="sm"
      class="w-full"
      :aria-label="$t('lens.dupes.show')"
      :items="[
        { value: 'all', label: t('lens.dupes.filterAll', { count: counts.open + counts.skipped }) },
        { value: 'open', label: t('lens.dupes.filterOpen', { count: counts.open }) },
        { value: 'skipped', label: t('lens.dupes.filterLater', { count: counts.skipped }) },
      ]"
    />
    <div class="flex items-center gap-2 ps-1.5">
      <UCheckbox :model-value="allSelected" :label="selected ? $t('lens.dupes.selectedGroups', { count: selected }) : $t('lens.dupes.selectAllGroups')" @update:model-value="emit('toggleAll')" />
      <UDropdownMenu
        v-if="selected"
        :items="[
          ...(level === 'duplicate' ? [{ label: t('lens.dupes.bulkUseRecommended'), icon: 'i-lucide-badge-check', onSelect: () => emit('bulk', 'recommended') }] : []),
          { label: t('lens.dupes.bulkKeepAll'), icon: 'i-lucide-circle-check', onSelect: () => emit('bulk', 'keep_all') },
          { label: t('lens.dupes.bulkDismiss'), icon: 'i-lucide-copy-x', onSelect: () => emit('bulk', 'dismiss') },
        ]"
        :content="{ align: 'end' }"
      >
        <UButton size="xs" color="primary" variant="soft" trailing-icon="i-lucide-chevron-down" class="ms-auto">{{ $t('lens.dupes.reviewSelected') }}</UButton>
      </UDropdownMenu>
    </div>
  </div>
</template>
