<script setup lang="ts">
import type { LensPerson } from '~/utils/types'

// Choose a person (to move faces to, or to merge with), or name a new one.
const props = withDefaults(defineProps<{ title: string; exclude?: string[]; allowNew?: boolean; multiple?: boolean }>(), {
  exclude: () => [],
  allowNew: true,
  multiple: false,
})
const emit = defineEmits<{ close: []; pick: [target: { person?: string; name?: string; people?: string[] }] }>()
const lens = useLens()
const { t } = useI18n()

const people = ref<LensPerson[] | null>(null)
const q = ref('')
const chosen = ref<Set<string>>(new Set())
onMounted(async () => {
  people.value = (await lens.people().catch(() => ({ people: [] as LensPerson[] }))).people
})
const list = computed(() => {
  const term = q.value.trim().toLocaleLowerCase()
  return (people.value ?? [])
    .filter((p) => !props.exclude.includes(p.id))
    .filter((p) => !term || p.name.toLocaleLowerCase().includes(term))
    .slice(0, 200)
})
const newName = computed(() => {
  const name = q.value.trim()
  return props.allowNew && name && !(people.value ?? []).some((p) => p.name.toLocaleLowerCase() === name.toLocaleLowerCase()) ? name : ''
})
function choose(p: LensPerson) {
  if (!props.multiple) return emit('pick', { person: p.id })
  const next = new Set(chosen.value)
  if (next.has(p.id)) next.delete(p.id)
  else next.add(p.id)
  chosen.value = next
}
</script>

<template>
  <UModal :open="true" :title="title" @update:open="(v: boolean) => !v && emit('close')">
    <template #body>
      <UInput v-model="q" icon="i-lucide-search" class="w-full" :placeholder="allowNew ? $t('lens.people.searchOrName') : $t('lens.people.search')" :aria-label="$t('lens.people.search')" autofocus @keydown.enter="newName && !list.length && emit('pick', { name: newName })" />
      <div v-if="!people" class="flex justify-center py-8" role="status"><UIcon name="i-lucide-loader-circle" class="size-5 animate-spin text-(--ui-text-muted)" /></div>
      <ul v-else class="mt-3 max-h-[50vh] space-y-0.5 overflow-y-auto">
        <li v-if="newName">
          <button type="button" class="flex w-full items-center gap-3 rounded-lg p-2 text-start hover:bg-(--ui-bg-elevated)" @click="emit('pick', { name: newName })">
            <span class="grid size-10 place-items-center rounded-full bg-(--ui-primary)/10 text-(--ui-primary)"><UIcon name="i-lucide-user-plus" class="size-5" /></span>
            <span class="text-sm">{{ t('lens.people.newPerson', { name: newName }) }}</span>
          </button>
        </li>
        <li v-for="p in list" :key="p.id">
          <button type="button" class="flex w-full items-center gap-3 rounded-lg p-2 text-start hover:bg-(--ui-bg-elevated)" :aria-pressed="multiple ? chosen.has(p.id) : undefined" @click="choose(p)">
            <span class="size-10 shrink-0 overflow-hidden rounded-full bg-(--ui-bg-elevated)"><img v-if="p.thumb" :src="p.thumb" alt="" class="size-full object-cover"></span>
            <span class="min-w-0 flex-1">
              <span class="block truncate text-sm font-medium" :class="p.name ? 'text-(--ui-text-highlighted)' : 'text-(--ui-text-muted) italic'">{{ p.name || $t('lens.people.unnamed') }}</span>
              <span class="block text-xs text-(--ui-text-muted)">{{ $t('lens.count', { count: p.assets }) }}</span>
            </span>
            <UIcon v-if="multiple && chosen.has(p.id)" name="i-lucide-circle-check" class="size-5 text-(--ui-primary)" />
          </button>
        </li>
        <li v-if="!list.length && !newName" class="py-6 text-center text-sm text-(--ui-text-muted)">{{ $t('lens.people.noneFound') }}</li>
      </ul>
    </template>
    <template v-if="multiple" #footer>
      <div class="flex w-full justify-end gap-2">
        <UButton color="neutral" variant="ghost" @click="emit('close')">{{ $t('common.cancel') }}</UButton>
        <UButton :disabled="!chosen.size" icon="i-lucide-merge" @click="emit('pick', { people: [...chosen] })">{{ $t('lens.people.mergeCount', { count: chosen.size }) }}</UButton>
      </div>
    </template>
  </UModal>
</template>
