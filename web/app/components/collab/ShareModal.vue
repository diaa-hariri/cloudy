<script setup lang="ts">
import type { AppId, ItemRole, Member, Person, ShareRole } from '~/utils/types'

// Sharing a list, an appointment or a reminder (D-190): only with accounts of this server that can use the
// app; no contacts, no e-mail invitations. The creator adds people, changes roles and removes them; someone
// it was shared with can leave.
const props = defineProps<{ app: AppId; base: string; title: string; owner: Person | null; members: Member[]; role: ItemRole }>()
const emit = defineEmits<{ changed: []; left: [] }>()
const open = defineModel<boolean>('open', { default: false })
const { t } = useI18n()
const api = useApi()
const toast = useToast()
const errorText = useErrorText()
const { session } = useSession()
const people = ref<Person[] | null>(null)
const busy = ref<string | null>(null)

// Read again at every opening: an account created or granted since appears, one deactivated is gone (the list
// shown meanwhile stays; the server checks every share anyway).
watch(open, async (v) => {
  if (v && props.role === 'owner') {
    const res = await api.get<{ people: Person[] }>(`/${props.app}/people`).catch(() => null)
    if (res) people.value = res.people
    else people.value ??= []
  }
})
const candidates = computed(() =>
  (people.value || []).filter((p) => !p.me && p.id !== props.owner?.id && !props.members.some((m) => m.id === p.id)),
)
const roles = computed(() => [
  { label: t('collab.roleEditor'), value: 'editor' },
  { label: t('collab.roleViewer'), value: 'viewer' },
])

async function run(id: string, fn: () => Promise<unknown>, done?: string) {
  busy.value = id
  try {
    await fn()
    if (done) toast.add({ title: done, color: 'success', icon: 'i-lucide-check' })
    emit('changed')
  } catch (e) {
    toast.add({ title: errorText(e), color: 'error', icon: 'i-lucide-circle-alert' })
  } finally {
    busy.value = null
  }
}
const add = (p: Person) => run(p.id, () => api.put(`${props.base}/members/${p.id}`, { role: 'editor' }), t('collab.added', { name: p.name }))
const setRole = (m: Member, role: ShareRole) => run(m.id, () => api.put(`${props.base}/members/${m.id}`, { role }))
const remove = (m: Member) => run(m.id, () => api.del(`${props.base}/members/${m.id}`), t('collab.removed', { name: m.name }))
async function leave() {
  const me = session.value?.user.id
  if (!me) return
  busy.value = me
  try {
    await api.del(`${props.base}/members/${me}`)
    open.value = false
    emit('left')
  } catch (e) {
    toast.add({ title: errorText(e), color: 'error', icon: 'i-lucide-circle-alert' })
  } finally {
    busy.value = null
  }
}
</script>

<template>
  <UModal v-model:open="open" :title="t('collab.shareTitle', { name: title })" :description="t('collab.shareHint')">
    <template #body>
      <ul class="flex flex-col gap-1" :aria-label="t('collab.peopleWithAccess')">
        <li v-if="owner" class="flex min-h-12 items-center gap-3">
          <CollabAvatar :person="owner" size="md" />
          <span class="min-w-0 flex-1 truncate font-medium">{{ owner.name }}</span>
          <span class="text-sm text-(--ui-text-muted)">{{ t('collab.roleOwner') }}</span>
        </li>
        <li v-for="m in members" :key="m.id" class="flex min-h-12 items-center gap-3">
          <CollabAvatar :person="m" size="md" />
          <span class="min-w-0 flex-1 truncate font-medium">{{ m.name }}</span>
          <template v-if="role === 'owner'">
            <USelect
              :model-value="m.role"
              :items="roles"
              size="sm"
              class="w-36"
              :aria-label="t('collab.roleOf', { name: m.name })"
              :disabled="busy === m.id"
              @update:model-value="(v: string) => setRole(m, v as ShareRole)"
            />
            <UButton icon="i-lucide-x" color="neutral" variant="ghost" :loading="busy === m.id" :aria-label="t('collab.remove', { name: m.name })" @click="remove(m)" />
          </template>
          <span v-else class="text-sm text-(--ui-text-muted)">{{ m.role === 'editor' ? t('collab.roleEditor') : t('collab.roleViewer') }}</span>
        </li>
      </ul>
      <template v-if="role === 'owner'">
        <p class="mt-5 mb-2 text-[12px] font-semibold uppercase tracking-[0.06em] text-(--ui-text-muted)">{{ t('collab.addPeople') }}</p>
        <p v-if="people && !candidates.length" class="text-sm text-(--ui-text-muted)">{{ t('collab.nobody', { app: t(`apps.${app}.name`) }) }}</p>
        <ul v-else class="flex flex-col gap-1">
          <li v-for="p in candidates" :key="p.id" class="flex min-h-12 items-center gap-3">
            <CollabAvatar :person="p" size="md" />
            <span class="min-w-0 flex-1 truncate">{{ p.name }}</span>
            <UButton icon="i-lucide-plus" color="neutral" variant="soft" :loading="busy === p.id" :aria-label="t('collab.add', { name: p.name })" @click="add(p)">{{ t('collab.share') }}</UButton>
          </li>
        </ul>
      </template>
      <UButton v-else class="mt-5" icon="i-lucide-log-out" color="neutral" variant="soft" :loading="busy === session?.user.id" @click="leave">{{ t('collab.leave') }}</UButton>
    </template>
  </UModal>
</template>
