<script setup lang="ts">
import type { AdminApp, AppId, LauncherApps } from '~/utils/types'
import { isProblem } from '~/utils/problem'

// Settings > Applications (D-189, design 05-gestion-des-applications): one row per app with its icon, role,
// state and switch. Administrators turn apps on (immediately, with Undo) or off (after a confirmation that
// says what stays); members see the same page read-only with who to ask. Nothing is ever deleted.
definePageMeta({ layout: 'app' })
const { t } = useI18n()
useHead({ title: () => t('appsSettings.title') })
const { session, load: reloadSession } = useSession()
const api = useApi()
const toast = useToast()
const errorText = useErrorText()
const f = useFormat()

const NEW: AppId[] = ['basket', 'agenda', 'tempo', 'flow']
const launcher = ref<LauncherApps | null>(null)
const details = ref<Record<string, AdminApp>>({})
const needsTwoFactor = ref(false)
const failed = ref<string | null>(null)
const busy = ref<AppId | null>(null)
const confirming = ref<AppId | null>(null)

const isAdmin = computed(() => !!session.value?.admin)
const canEdit = computed(() => isAdmin.value && !needsTwoFactor.value && !failed.value)

async function load() {
  failed.value = null
  try {
    launcher.value = await api.get<LauncherApps>('/apps')
  } catch (e) {
    failed.value = errorText(e)
    return
  }
  if (!isAdmin.value) return
  try {
    const r = await api.get<{ apps: AdminApp[] }>('/admin/apps')
    details.value = Object.fromEntries(r.apps.map((a) => [a.id, a]))
  } catch (e) {
    if (isProblem(e) && e.code === 'two_factor_required') needsTwoFactor.value = true
    else failed.value = errorText(e)
  }
}
onMounted(load)

const rows = computed(() => (launcher.value?.apps ?? []).map((a) => ({
  ...a,
  on: details.value[a.id]?.enabled ?? a.on ?? true,
  members: details.value[a.id]?.members,
  items: details.value[a.id]?.items ?? null,
})))
const onCount = computed(() => rows.value.filter((r) => r.on).length)
const admins = computed(() => launcher.value?.admins ?? [])
const askWho = computed(() => (admins.value.length ? t('appsSettings.askNamed', { names: f.list(admins.value) }) : t('appsSettings.askAdmin')))
const appName = (id: AppId) => t(`apps.${id}.name`)

async function apply(id: AppId, on: boolean, undoable: boolean) {
  busy.value = id
  try {
    const d = await api.put<AdminApp>(`/admin/apps/${id}`, { enabled: on })
    details.value = { ...details.value, [id]: { ...details.value[id]!, ...d } }
    await reloadSession()
    toast.add({
      title: on ? t('appsSettings.turnedOn', { app: appName(id) }) : t('appsSettings.turnedOff', { app: appName(id) }),
      color: 'success',
      actions: undoable ? [{ label: t('common.undo'), onClick: () => { apply(id, !on, false) } }] : undefined,
    })
  } catch (e) {
    toast.add({ title: errorText(e), color: 'error' })
  } finally {
    busy.value = null
    confirming.value = null
  }
}

function toggle(id: AppId, on: boolean) {
  if (!canEdit.value) return
  // Turning on is immediate and can be undone; turning off touches everyone, so it asks first.
  if (on) apply(id, true, true)
  else confirming.value = id
}

const confirmRow = computed(() => rows.value.find((r) => r.id === confirming.value) ?? null)
const confirmBody = computed(() => {
  const r = confirmRow.value
  if (!r) return ''
  const who = r.members !== undefined ? t('appsSettings.offWho', r.members) : ''
  const kept = r.items ? t('appsSettings.offItems', { app: appName(r.id), count: f.number(r.items) }, r.items) : t('appsSettings.offKept', { app: appName(r.id) })
  return [t('appsSettings.offBody', { app: appName(r.id) }), who, kept].filter(Boolean).join(' ')
})

// Who can use an app: the accounts and a switch each (their role; the app's state applies on top).
type Member = { id: string; email: string; name: string | null; has_access: boolean }
const accessFor = ref<AppId | null>(null)
const members = ref<Member[] | null>(null)
const savingMember = ref<string | null>(null)
async function openAccess(id: AppId) {
  accessFor.value = id
  members.value = null
  try {
    members.value = (await api.get<{ members: Member[] }>(`/admin/apps/${id}/members`)).members
  } catch (e) {
    toast.add({ title: errorText(e), color: 'error' })
    accessFor.value = null
  }
}
async function setMember(m: Member, v: boolean) {
  if (!accessFor.value) return
  savingMember.value = m.id
  try {
    await api.patch(`/admin/users/${m.id}`, { apps: { [accessFor.value]: v } })
    m.has_access = v
    const d = details.value[accessFor.value]
    if (d) d.members += v ? 1 : -1
    if (m.email === session.value?.user.email) await reloadSession()
  } catch (e) {
    toast.add({ title: errorText(e), color: 'error' })
  } finally {
    savingMember.value = null
  }
}
</script>

<template>
  <HomeFrame>
    <div class="mx-auto flex w-full max-w-3xl flex-col gap-6">
      <div class="flex flex-col gap-1.5">
        <h1 class="font-title text-[30px] font-semibold leading-tight tracking-[-0.03em] text-(--ui-text-highlighted)">{{ $t('appsSettings.title') }}</h1>
        <p class="text-[15px] text-(--ui-text-muted)">
          {{ $t('appsSettings.subtitle') }}
          <template v-if="launcher"> {{ $t('appsSettings.onCount', onCount) }}</template>
        </p>
      </div>

      <UAlert v-if="failed" color="error" variant="subtle" icon="i-lucide-circle-alert" :title="failed" />
      <UAlert
        v-else-if="needsTwoFactor"
        color="warning"
        variant="subtle"
        icon="i-lucide-shield-alert"
        :title="$t('admin.twoFactorTitle')"
        :description="$t('admin.twoFactorBody')"
        :actions="[{ label: $t('account.enable'), to: '/account?tab=security' }]"
      />
      <p v-else-if="launcher && !isAdmin" class="flex items-start gap-2 rounded-xl bg-(--tint-info) px-4 py-3 text-sm text-(--fg-info)">
        <UIcon name="i-lucide-lock" class="mt-0.5 size-4 shrink-0" />
        <span>{{ $t('appsSettings.readOnly') }} {{ askWho }}</span>
      </p>

      <div v-if="!launcher && !failed" class="space-y-2" role="status" :aria-label="$t('common.loading')">
        <USkeleton v-for="i in 3" :key="i" class="h-[76px] rounded-2xl" />
      </div>

      <ul v-else-if="launcher" class="divide-y divide-(--ui-border) overflow-hidden rounded-[22px] border border-(--ui-border) bg-(--ui-bg)">
        <li v-for="r in rows" :key="r.id" class="flex flex-wrap items-center gap-x-4 gap-y-2 px-4 py-4 sm:px-5">
          <img :src="`/brand/${r.id}.svg`" alt="" width="44" height="44" class="size-11 shrink-0 transition-[filter,opacity]" :class="r.on ? '' : 'opacity-60 grayscale'">
          <div class="min-w-0 flex-1">
            <p class="flex flex-wrap items-center gap-2">
              <span :id="`app-${r.id}`" class="text-base font-semibold text-(--ui-text-highlighted)">{{ appName(r.id) }}</span>
              <span v-if="NEW.includes(r.id)" class="rounded-full bg-(--cloudy-basket-tint) px-2 py-0.5 text-[11px] font-semibold text-(--cloudy-basket-on-tint)">{{ $t('appsSettings.new') }}</span>
            </p>
            <p class="text-[13.5px] text-(--ui-text-muted)">{{ $t(`apps.${r.id}.role`) }}</p>
            <p class="mt-0.5 text-[12.5px] font-medium" :class="r.on ? 'text-(--ui-success)' : 'text-(--ui-text-dimmed)'">
              {{ r.on ? $t('appsSettings.on') : $t('appsSettings.offKeptShort') }}
              <template v-if="r.members !== undefined"> · {{ $t('appsSettings.members', r.members) }}</template>
            </p>
          </div>
          <UButton v-if="canEdit" color="neutral" variant="ghost" size="sm" icon="i-lucide-users" :aria-label="$t('appsSettings.accessTo', { app: appName(r.id) })" @click="openAccess(r.id)">
            <span class="hidden sm:inline">{{ $t('appsSettings.access') }}</span>
          </UButton>
          <USwitch
            :model-value="r.on"
            :disabled="!canEdit || busy !== null"
            :loading="busy === r.id"
            :aria-labelledby="`app-${r.id}`"
            @update:model-value="(v: boolean) => toggle(r.id, v)"
          />
        </li>
      </ul>

      <p v-if="launcher" class="text-[13px] leading-relaxed text-(--ui-text-dimmed)">{{ $t('appsSettings.footnote') }}</p>
    </div>

    <UModal :open="!!confirming" :title="confirmRow ? $t('appsSettings.offTitle', { app: appName(confirmRow.id) }) : ''" :description="confirmBody" @update:open="(v) => !v && (confirming = null)">
      <template #footer>
        <div class="flex w-full justify-end gap-2">
          <UButton color="neutral" variant="ghost" @click="confirming = null">{{ $t('common.cancel') }}</UButton>
          <UButton color="neutral" :loading="busy !== null" @click="confirming && apply(confirming, false, false)">{{ $t('appsSettings.offConfirm') }}</UButton>
        </div>
      </template>
    </UModal>

    <UModal :open="!!accessFor" :title="accessFor ? $t('appsSettings.accessFor', { app: appName(accessFor) }) : ''" :description="$t('appsSettings.accessHelp')" @update:open="(v) => !v && (accessFor = null)">
      <template #body>
        <div v-if="!members" class="space-y-2" role="status" :aria-label="$t('common.loading')"><USkeleton v-for="i in 3" :key="i" class="h-12 rounded-xl" /></div>
        <p v-else-if="!members.length" class="py-6 text-center text-sm text-(--ui-text-muted)">{{ $t('appsSettings.noMembers') }}</p>
        <ul v-else class="divide-y divide-(--ui-border)">
          <li v-for="m in members" :key="m.id" class="flex items-center gap-3 py-2.5">
            <div class="min-w-0 flex-1">
              <p :id="`m-${m.id}`" class="truncate text-sm font-medium text-(--ui-text-highlighted)"><bdi>{{ m.name || m.email }}</bdi></p>
              <p v-if="m.name" class="truncate text-xs text-(--ui-text-muted)" dir="ltr">{{ m.email }}</p>
            </div>
            <USwitch :model-value="m.has_access" :loading="savingMember === m.id" :disabled="savingMember !== null" :aria-labelledby="`m-${m.id}`" @update:model-value="(v: boolean) => setMember(m, v)" />
          </li>
        </ul>
      </template>
    </UModal>
  </HomeFrame>
</template>
