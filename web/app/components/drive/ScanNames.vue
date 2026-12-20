<script setup lang="ts">
import type { ScanNameSuggestion } from '~/composables/useDrive'

// Name suggestions for scanned documents in this folder (D-174): read from the content on the server,
// renamed only when the person chooses (or in automatic mode, with Undo). Edit keeps the person's own name.
const props = defineProps<{ folderId: string; canEdit: boolean }>()
const { t } = useI18n()
const drive = useDrive()
const toast = useToast()
const errorText = useErrorText()
const { unread } = useNotifications()

const items = ref<ScanNameSuggestion[]>([])
const editing = ref<string | null>(null)
const draft = ref('')
const busy = ref<string | null>(null)
const expanded = ref(false)

async function load() {
  if (!props.canEdit) return (items.value = [])
  try {
    items.value = (await drive.scanNames(props.folderId)).suggestions
  } catch {
    items.value = [] // suggestions are optional: the folder works without them
  }
}
watch(() => [props.folderId, props.canEdit], load, { immediate: true })
watch(drive.revision, load)
watch(unread, (now, before) => { if (now > before) load() }) // "name suggested" arrives as a notification

const shown = computed(() => (expanded.value ? items.value : items.value.slice(0, 3)))

function edit(item: ScanNameSuggestion) {
  editing.value = item.id
  draft.value = item.suggestion.replace(/\.pdf$/i, '')
}

async function apply(item: ScanNameSuggestion, own?: string) {
  busy.value = item.id
  try {
    const name = own === undefined ? undefined : own.trim().replace(/\.pdf$/i, '') + '.pdf'
    const r = await drive.applyScanName(item.id, name)
    editing.value = null
    items.value = items.value.filter((i) => i.id !== item.id)
    drive.changed()
    toast.add({
      title: t('drive.scanNames.renamed', { name: r.node.name }),
      color: 'success',
      icon: 'i-lucide-circle-check',
      duration: 8000,
      actions: [{
        label: t('drive.scanNames.undo'),
        icon: 'i-lucide-undo-2',
        color: 'neutral',
        variant: 'outline',
        onClick: async () => {
          try {
            await drive.undoScanName(item.id)
            drive.changed()
          } catch (e) {
            toast.add({ title: errorText(e, { nothing_to_undo: t('drive.scanNames.cannotUndo') }), color: 'error' })
          }
        },
      }],
    })
  } catch (e) {
    toast.add({ title: errorText(e), color: 'error' })
  } finally {
    busy.value = null
  }
}

async function keep(item: ScanNameSuggestion) {
  busy.value = item.id
  try {
    await drive.dismissScanName(item.id)
    items.value = items.value.filter((i) => i.id !== item.id)
  } catch (e) {
    toast.add({ title: errorText(e), color: 'error' })
  } finally {
    busy.value = null
  }
}
</script>

<template>
  <section v-if="items.length" class="rounded-2xl border border-(--ui-border) bg-(--ui-bg) p-4" :aria-label="$t('drive.scanNames.title')">
    <div class="flex items-center gap-2">
      <UIcon name="i-lucide-scan-text" class="size-5 text-(--cloudy-drive-fill)" />
      <h2 class="flex-1 text-[15px] font-semibold text-(--ui-text-highlighted)">{{ $t('drive.scanNames.title') }}</h2>
      <UButton to="/account?tab=preferences" color="neutral" variant="ghost" size="sm" icon="i-lucide-settings-2" :aria-label="$t('drive.scanNames.settings')" />
    </div>
    <ul class="mt-2 divide-y divide-(--ui-border)">
      <li v-for="item in shown" :key="item.id" class="flex flex-wrap items-center gap-x-3 gap-y-2 py-2.5">
        <UIcon name="i-lucide-file-text" class="size-5 shrink-0 text-(--ui-text-dimmed)" />
        <div class="min-w-0 flex-1">
          <form v-if="editing === item.id" class="flex items-center gap-2" @submit.prevent="apply(item, draft)">
            <UInput v-model="draft" autofocus class="min-w-0 flex-1" :aria-label="$t('drive.scanNames.newName')" @keydown.esc="editing = null">
              <template #trailing><span class="text-sm text-(--ui-text-dimmed)">.pdf</span></template>
            </UInput>
            <UButton type="submit" :loading="busy === item.id" :disabled="!draft.trim()">{{ $t('drive.scanNames.save') }}</UButton>
            <UButton color="neutral" variant="ghost" @click="editing = null">{{ $t('common.cancel') }}</UButton>
          </form>
          <template v-else>
            <p class="truncate font-medium text-(--ui-text-highlighted)" dir="auto">{{ item.suggestion }}</p>
            <p class="truncate text-sm text-(--ui-text-dimmed)" dir="auto">{{ $t('drive.scanNames.now', { name: item.name }) }}</p>
          </template>
        </div>
        <div v-if="editing !== item.id" class="flex shrink-0 items-center gap-1.5">
          <UButton size="sm" icon="i-lucide-check" :loading="busy === item.id" :aria-label="$t('drive.scanNames.renameTo', { name: item.suggestion })" @click="apply(item)">{{ $t('drive.scanNames.rename') }}</UButton>
          <UButton size="sm" color="neutral" variant="outline" icon="i-lucide-pencil" :aria-label="$t('drive.scanNames.editFor', { name: item.name })" @click="edit(item)" />
          <UButton size="sm" color="neutral" variant="ghost" :disabled="busy === item.id" @click="keep(item)">{{ $t('drive.scanNames.keep') }}</UButton>
        </div>
      </li>
    </ul>
    <UButton v-if="items.length > 3" color="neutral" variant="link" size="sm" class="mt-1 px-0" @click="expanded = !expanded">
      {{ expanded ? $t('drive.scanNames.fewer') : $t('drive.scanNames.all', { count: items.length }) }}
    </UButton>
  </section>
</template>
