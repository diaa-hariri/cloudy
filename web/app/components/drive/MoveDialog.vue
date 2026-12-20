<script setup lang="ts">
import type { DriveNode } from '~/utils/types'

// Folder picker for move and copy: browse from My Drive; folders being moved cannot be chosen. With `pick`, it
// only chooses a folder one can add files to (Smart Scan's "save the original in").
const props = defineProps<{ items: DriveNode[]; copy: boolean; pick?: string }>()
const emit = defineEmits<{ close: []; confirm: [target: string, name: string] }>()
const drive = useDrive()
const errorText = useErrorText()
const current = ref<DriveNode | null>(null)
const folders = ref<DriveNode[] | null>(null)
const error = ref('')
const moving = new Set(props.items.map((i) => i.id))

async function go(id?: string) {
  folders.value = null
  error.value = ''
  try {
    const r = await drive.children(id || (await drive.root()).id)
    current.value = r.folder
    folders.value = r.items.filter((i) => i.kind === 'folder')
  } catch (e) {
    error.value = errorText(e)
  }
}
onMounted(() => go())
const blocked = computed(() => !current.value || moving.has(current.value.id) || current.value.role === 'viewer' || (!props.pick && !props.copy && props.items.every((i) => i.parent_id === current.value!.id)))
</script>

<template>
  <UModal :open="true" :title="pick || (copy ? $t('drive.move.copyTitle', { count: items.length }) : $t('drive.move.title', { count: items.length }))" @update:open="(v: boolean) => !v && emit('close')">
    <template #body>
      <nav v-if="current?.breadcrumbs" class="mb-3 flex flex-wrap items-center gap-0.5 text-sm" :aria-label="$t('drive.path')">
        <template v-for="(c, i) in current.breadcrumbs" :key="c.id">
          <UIcon v-if="i" name="i-lucide-chevron-right" class="size-3.5 text-(--ui-text-dimmed) rtl:rotate-180" />
          <button type="button" class="rounded px-1 py-0.5 hover:bg-(--ui-bg-elevated)" :class="i === current.breadcrumbs.length - 1 ? 'font-semibold' : 'text-(--ui-text-muted)'" @click="go(c.id)">
            {{ c.is_root ? $t('drive.nav.mine') : c.name }}
          </button>
        </template>
      </nav>
      <UAlert v-if="error" color="error" variant="subtle" :title="error" />
      <div v-else-if="!folders" class="space-y-2"><USkeleton v-for="i in 4" :key="i" class="h-10" /></div>
      <p v-else-if="!folders.length" class="py-8 text-center text-sm text-(--ui-text-muted)">{{ $t('drive.move.noFolders') }}</p>
      <ul v-else class="max-h-72 overflow-y-auto rounded-lg ring-1 ring-(--ui-border)">
        <li v-for="f in folders" :key="f.id" class="border-b border-(--ui-border) last:border-0">
          <button
            type="button"
            class="flex w-full items-center gap-3 px-3 py-2 text-start text-sm hover:bg-(--ui-bg-elevated) disabled:opacity-50"
            :disabled="moving.has(f.id)"
            @click="go(f.id)"
          >
            <DriveIcon :node="f" size="sm" />
            <span class="flex-1 truncate">{{ f.name }}</span>
            <UIcon name="i-lucide-chevron-right" class="size-4 text-(--ui-text-dimmed) rtl:rotate-180" />
          </button>
        </li>
      </ul>
    </template>
    <template #footer>
      <div class="flex w-full justify-end gap-2">
        <UButton color="neutral" variant="ghost" @click="emit('close')">{{ $t('common.cancel') }}</UButton>
        <UButton :disabled="blocked" :icon="pick ? 'i-lucide-folder-check' : copy ? 'i-lucide-copy' : 'i-lucide-folder-input'" @click="emit('confirm', current!.id, current!.is_root ? $t('drive.nav.mine') : current!.name)">
          {{ pick ? $t('scan.chooseHere') : copy ? $t('drive.move.copyHere') : $t('drive.move.moveHere') }}
        </UButton>
      </div>
    </template>
  </UModal>
</template>
