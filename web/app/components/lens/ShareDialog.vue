<script setup lang="ts">
import type { LensShare, Recipient } from '~/utils/types'

// Owner's sharing dialog for one album: people with access, their role, adding and removing.
const props = defineProps<{ albumId: string; title: string }>()
const emit = defineEmits<{ close: []; changed: [] }>()
const lens = useLens()
const toast = useToast()
const errorText = useErrorText()
const { t } = useI18n()

const shares = ref<LensShare[] | null>(null)
const picked = ref<Recipient[]>([])
const role = ref<LensShare['role']>('viewer')
const busy = ref(false)
const roles = computed(() => [
  { label: t('lens.shared.viewer'), value: 'viewer', description: t('lens.shared.viewerHint') },
  { label: t('lens.shared.contributor'), value: 'contributor', description: t('lens.shared.contributorHint') },
])

onMounted(async () => {
  try {
    shares.value = (await lens.shares(props.albumId)).shares
  } catch (e) {
    toast.add({ title: errorText(e), color: 'error' })
    emit('close')
  }
})

// The picked accounts go through the existing album share request one by one; any that fail stay selected.
async function add() {
  if (!picked.value.length) return
  busy.value = true
  const failed: Recipient[] = []
  for (const r of picked.value) {
    try {
      shares.value = (await lens.share(props.albumId, r.email, role.value)).shares
    } catch (e) {
      failed.push(r)
      toast.add({ title: errorText(e), color: 'error' })
    }
  }
  if (failed.length < picked.value.length) emit('changed')
  picked.value = failed
  busy.value = false
}
async function change(s: LensShare, next: LensShare['role']) {
  try {
    shares.value = (await lens.share(props.albumId, s.email, next)).shares
  } catch (e) {
    toast.add({ title: errorText(e), color: 'error' })
  }
}
async function remove(s: LensShare) {
  try {
    await lens.unshare(props.albumId, s.email)
    shares.value = shares.value?.filter((x) => x.email !== s.email) ?? null
    emit('changed')
  } catch (e) {
    toast.add({ title: errorText(e), color: 'error' })
  }
}
</script>

<template>
  <UModal :open="true" :title="$t('lens.shared.shareTitle', { title })" :description="$t('lens.shared.shareHint')" @update:open="(v: boolean) => !v && emit('close')">
    <template #body>
      <form class="flex flex-col gap-2" @submit.prevent="add">
        <CollabRecipientPicker v-model="picked" app="lens" :exclude="shares?.map((s) => s.email) ?? []" :disabled="busy" />
        <div class="flex flex-wrap items-center justify-end gap-2">
          <USelect v-model="role" :items="roles" class="w-40" :aria-label="$t('lens.shared.role')" />
          <UButton type="submit" :loading="busy" :disabled="!picked.length" data-testid="share-picked">
            {{ picked.length > 1 ? $t('recipients.shareWith', picked.length) : $t('lens.shared.add') }}
          </UButton>
        </div>
      </form>
      <div v-if="!shares" class="flex justify-center py-6" role="status"><UIcon name="i-lucide-loader-circle" class="size-5 animate-spin text-(--ui-text-muted)" /></div>
      <p v-else-if="!shares.length" class="py-6 text-center text-sm text-(--ui-text-muted)">{{ $t('lens.shared.nobody') }}</p>
      <ul v-else class="mt-4 divide-y divide-(--ui-border)">
        <li v-for="s in shares" :key="s.email" class="flex items-center gap-3 py-2.5">
          <UAvatar :alt="s.name || s.email" size="sm" />
          <div class="min-w-0 flex-1">
            <p class="truncate text-sm font-medium text-(--ui-text-highlighted)">{{ s.name || s.email }}</p>
            <p class="truncate text-xs text-(--ui-text-muted)">{{ s.email }}</p>
          </div>
          <USelect :model-value="s.role" :items="roles" size="sm" class="w-36" :aria-label="$t('lens.shared.roleOf', { name: s.name || s.email })" @update:model-value="(v: string) => change(s, v as LensShare['role'])" />
          <UButton icon="i-lucide-x" size="sm" color="neutral" variant="ghost" :aria-label="$t('lens.shared.remove', { name: s.name || s.email })" @click="remove(s)" />
        </li>
      </ul>
      <p class="mt-4 flex gap-2 text-xs text-(--ui-text-muted)"><UIcon name="i-lucide-shield-check" class="size-4 shrink-0" />{{ $t('lens.shared.revocation') }}</p>
      <div class="mt-6 border-t border-(--ui-border) pt-5"><ShareLinks type="lens_album" :id="albumId" /></div>
    </template>
  </UModal>
</template>
