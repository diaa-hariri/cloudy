<script setup lang="ts">
import type { DriveGrant, DriveNode, Recipient } from '~/utils/types'

// People with access to one item (owner only). Access covers everything inside a shared folder.
const props = defineProps<{ item: DriveNode }>()
const emit = defineEmits<{ close: [] }>()
const { t } = useI18n()
const drive = useDrive()
const errorText = useErrorText()
const grants = ref<DriveGrant[] | null>(null)
const picked = ref<Recipient[]>([])
const role = ref<'viewer' | 'editor'>('viewer')
const error = ref('')
const busy = ref(false)
const roles = computed(() => [
  { label: t('drive.share.viewer'), value: 'viewer', description: t('drive.share.viewerHint') },
  { label: t('drive.share.editor'), value: 'editor', description: t('drive.share.editorHint') },
])
onMounted(async () => {
  try {
    grants.value = (await drive.grants(props.item.id)).grants
  } catch (e) {
    error.value = errorText(e)
  }
})
const known = {
  recipient_not_found: t('drive.share.notFound'),
  share_with_self: t('drive.share.self'),
  in_trash: t('drive.errors.inTrash'),
  root_immutable: t('drive.errors.forbidden'),
}
// The picked accounts go through the existing grant request one by one; any that fail stay selected.
async function add() {
  if (!picked.value.length) return
  busy.value = true
  error.value = ''
  const failed: Recipient[] = []
  for (const r of picked.value) {
    try {
      grants.value = (await drive.share(props.item.id, r.email, role.value)).grants
    } catch (e) {
      failed.push(r)
      error.value = errorText(e, known)
    }
  }
  if (failed.length < picked.value.length) drive.changed()
  picked.value = failed
  busy.value = false
}
async function change(g: DriveGrant, value: 'viewer' | 'editor') {
  try {
    grants.value = (await drive.share(props.item.id, g.email, value)).grants
  } catch (e) {
    error.value = errorText(e, known)
  }
}
// Design 51: each person's access as a segmented choice; "None" removes it.
function setAccess(g: DriveGrant, value: 'none' | 'viewer' | 'editor') {
  if (value === g.role) return
  return value === 'none' ? remove(g) : change(g, value)
}
const initials = (v: string) => v.split(/[\s@.]+/).filter(Boolean).map((w) => w[0]).slice(0, 2).join('').toUpperCase()
const PALETTE = ['#FF8A3D', '#4A5CF0', '#0E9C80', '#C04FD8', '#E5484D', '#2B9BD8']
const avatar = (key: string) => {
  let h = 0
  for (const c of key) h = (h * 31 + c.charCodeAt(0)) >>> 0
  return PALETTE[h % PALETTE.length]
}
async function remove(g: DriveGrant) {
  try {
    grants.value = (await drive.unshare(props.item.id, g.id)).grants
    drive.changed()
  } catch (e) {
    error.value = errorText(e, known)
  }
}
</script>

<template>
  <UModal
    :open="true"
    :title="$t('drive.share.title', { name: item.name })"
    :description="item.kind === 'folder' ? $t('drive.share.folderHint') : $t('drive.share.fileHint')"
    :ui="{ content: 'max-w-[520px] rounded-[22px] divide-y-0', title: 'font-title text-2xl font-semibold tracking-[-0.03em]', header: 'border-0 pb-0', footer: 'border-0 pt-0' }"
    @update:open="(v: boolean) => !v && emit('close')"
  >
    <template #body>
      <form class="flex flex-col gap-2" @submit.prevent="add">
        <CollabRecipientPicker v-model="picked" app="drive" :exclude="grants?.map((g) => g.email) ?? []" :disabled="busy" />
        <div class="flex flex-wrap items-center justify-end gap-2">
          <USelect v-model="role" :items="roles" size="lg" class="w-36" :aria-label="$t('drive.share.role')" />
          <UButton type="submit" size="lg" class="rounded-control" :loading="busy" :disabled="!picked.length" icon="i-lucide-user-plus" data-testid="share-picked">
            {{ picked.length > 1 ? $t('recipients.shareWith', picked.length) : $t('drive.share.add') }}
          </UButton>
        </div>
      </form>
      <p v-if="error" class="mt-2 text-sm text-(--ui-error)" role="alert">{{ error }}</p>
      <p class="mt-2 text-xs text-(--ui-text-muted)">{{ $t('drive.share.accountsOnly') }}</p>

      <h3 class="mt-5 text-sm font-semibold text-(--ui-text-highlighted)">{{ $t('drive.share.people') }}</h3>
      <div v-if="!grants" class="mt-2 space-y-2"><USkeleton v-for="i in 2" :key="i" class="h-11" /></div>
      <p v-else-if="!grants.length" class="mt-2 text-sm text-(--ui-text-muted)">{{ $t('drive.share.nobody') }}</p>
      <ul v-else class="mt-2 space-y-1">
        <li v-for="g in grants" :key="g.id" class="flex items-center gap-3 py-1.5">
          <span class="grid size-9 shrink-0 place-items-center rounded-full text-[13px] font-semibold text-white" :style="{ background: avatar(g.email) }" aria-hidden="true">{{ initials(g.name || g.email) }}</span>
          <div class="min-w-0 flex-1">
            <p class="truncate text-sm font-semibold text-(--ui-text-highlighted)">{{ g.name || g.email }}</p>
            <p v-if="g.name" class="truncate text-xs text-(--ui-text-muted)" dir="ltr">{{ g.email }}</p>
          </div>
          <div class="flex shrink-0 gap-0.5 rounded-[10px] bg-(--ui-bg-elevated) p-0.5" role="radiogroup" :aria-label="$t('drive.share.roleFor', { name: g.name || g.email })">
            <button
              v-for="r in (['none', 'viewer', 'editor'] as const)"
              :key="r"
              type="button"
              role="radio"
              :aria-checked="g.role === r"
              class="h-8 rounded-[8px] px-2.5 text-xs font-semibold transition-colors"
              :class="g.role === r ? 'bg-(--ui-bg) text-(--ui-text-highlighted) shadow-sm' : 'text-(--ui-text-muted) hover:text-(--ui-text-highlighted)'"
              @click="setAccess(g, r)"
            >
              {{ $t(`drive.share.${r}`) }}
            </button>
          </div>
        </li>
      </ul>
      <div class="mt-5 rounded-2xl bg-(--ui-bg-elevated)/60 p-4 ring-1 ring-(--ui-border)"><ShareLinks type="drive_node" :id="item.id" /></div>
    </template>
    <template #footer>
      <div class="flex w-full justify-end">
        <UButton size="lg" class="rounded-control px-5" @click="emit('close')">{{ $t('drive.share.done') }}</UButton>
      </div>
    </template>
  </UModal>
</template>
