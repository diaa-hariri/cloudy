<script setup lang="ts">
import type { DriveNode } from '~/utils/types'
import { DEFAULT_FOLDER_TONE, FOLDER_TONES, toneStyle, type Tone } from '~/utils/files'

// New folder (design 53: name and colour) or rename. When renaming a file, the extension stays outside the
// selection so typing replaces only the base name.
const props = defineProps<{ mode: 'folder' | 'rename'; item?: DriveNode; parentId?: string; parentName?: string }>()
const emit = defineEmits<{ close: [] }>()
const { t } = useI18n()
const drive = useDrive()
const errorText = useErrorText()
const name = ref(props.item?.name ?? '')
const color = ref<Tone>(DEFAULT_FOLDER_TONE)
const COLORS = FOLDER_TONES
const error = ref('')
const busy = ref(false)
const input = useTemplateRef<{ inputRef: HTMLInputElement }>('input')
onMounted(() =>
  nextTick(() => {
    const el = input.value?.inputRef
    if (!el) return
    el.focus()
    const dot = props.item?.kind === 'file' ? name.value.lastIndexOf('.') : -1
    el.setSelectionRange(0, dot > 0 ? dot : name.value.length)
  }),
)
async function submit() {
  const value = name.value.trim()
  if (!value) return
  busy.value = true
  error.value = ''
  try {
    if (props.mode === 'folder') await drive.createFolder(props.parentId!, value, color.value)
    else if (value !== props.item!.name) await drive.update(props.item!.id, { name: value, version: props.item!.metadata_version })
    drive.changed()
    emit('close')
  } catch (e) {
    error.value = errorText(e, {
      name_conflict: t('drive.errors.nameConflict'),
      invalid_name: t('drive.errors.invalidName'),
      version_conflict: t('drive.errors.changedMeanwhile'),
      drive_forbidden: t('drive.errors.forbidden'),
    })
  } finally {
    busy.value = false
  }
}
</script>

<template>
  <UModal
    :open="true"
    :title="mode === 'folder' ? $t('drive.newFolder.title') : $t('drive.actions.rename')"
    :description="mode === 'folder' && parentName ? $t('drive.newFolder.in', { folder: parentName }) : undefined"
    :ui="{ content: 'max-w-[440px] rounded-[22px] divide-y-0', title: 'font-title text-2xl font-semibold tracking-[-0.03em]', header: 'border-0 pb-0', footer: 'border-0 pt-0' }"
    @update:open="(v: boolean) => !v && emit('close')"
  >
    <template #body>
      <form id="drive-name" class="space-y-5" @submit.prevent="submit">
        <UFormField :label="mode === 'folder' ? undefined : $t('drive.columns.name')" :error="error || undefined">
          <UInput
            ref="input"
            v-model="name"
            size="xl"
            class="w-full"
            maxlength="255"
            autocomplete="off"
            :placeholder="mode === 'folder' ? $t('drive.newFolder.placeholder') : undefined"
            :aria-label="$t('drive.columns.name')"
          />
        </UFormField>
        <fieldset v-if="mode === 'folder'">
          <legend class="mb-2 text-sm font-semibold text-(--ui-text-highlighted)">{{ $t('drive.newFolder.color') }}</legend>
          <div class="flex flex-wrap gap-2">
            <button
              v-for="c in COLORS"
              :key="c"
              type="button"
              class="grid h-10 w-10 place-items-center rounded-control border-2 transition-colors"
              :class="color === c ? 'border-(--ui-text-highlighted)' : 'border-transparent'"
              :style="toneStyle(c)"
              :aria-pressed="color === c"
              :aria-label="$t(`drive.colors.${c}`)"
              @click="color = c"
            >
              <UIcon name="i-lucide-folder" class="size-[18px]" />
            </button>
          </div>
        </fieldset>
      </form>
    </template>
    <template #footer>
      <div class="flex w-full justify-end gap-2">
        <UButton color="neutral" variant="outline" size="lg" @click="emit('close')">{{ $t('common.cancel') }}</UButton>
        <UButton type="submit" form="drive-name" size="lg" :loading="busy" :disabled="!name.trim()">{{ mode === 'folder' ? $t('drive.actions.create') : $t('drive.actions.rename') }}</UButton>
      </div>
    </template>
  </UModal>
</template>
