<script setup lang="ts">
// One account's devices in the administration: who is signed in where, and signing one device out.
type Device = { id: string; name: string; kind: string; platform: string | null; status: string; current: boolean; signed_in: boolean; last_seen_at: string | null; last_ip: string | null }
const props = defineProps<{ accountId: string; locked?: boolean }>()
const api = useApi()
const f = useFormat()
const toast = useToast()
const errorText = useErrorText()
const { t } = useI18n()
const devices = ref<Device[] | null>(null)
const busy = ref<string | null>(null)

async function load() {
  devices.value = (await api.get<{ devices: Device[] }>(`/admin/users/${props.accountId}/devices`).catch(() => ({ devices: [] }))).devices
}
watch(() => props.accountId, load, { immediate: true })

async function signOut(d: Device) {
  busy.value = d.id
  try {
    await api.post(`/admin/users/${props.accountId}/devices/${d.id}/revoke`)
    toast.add({ title: t('admin.devices.signedOut', { name: d.name }), color: 'success' })
    await load()
  } catch (e) {
    toast.add({ title: errorText(e), color: 'error' })
  } finally {
    busy.value = null
  }
}
const icon = (d: Device) => (d.kind === 'mobile' ? 'i-lucide-smartphone' : d.kind === 'tablet' ? 'i-lucide-tablet' : d.kind === 'app' ? 'i-lucide-app-window' : 'i-lucide-monitor')
</script>

<template>
  <section class="space-y-2 border-t border-(--ui-border) pt-5">
    <h3 class="text-sm font-semibold text-(--ui-text-highlighted)">{{ $t('admin.devices.title') }}</h3>
    <div v-if="!devices" class="space-y-2"><USkeleton class="h-12" /><USkeleton class="h-12" /></div>
    <p v-else-if="!devices.length" class="text-sm text-(--ui-text-muted)">{{ $t('admin.devices.none') }}</p>
    <ul v-else class="divide-y divide-(--ui-border)">
      <li v-for="d in devices" :key="d.id" class="flex items-center gap-3 py-2.5">
        <UIcon :name="icon(d)" class="size-5 shrink-0 text-(--ui-text-muted)" />
        <div class="min-w-0 flex-1">
          <p class="flex items-center gap-2 truncate text-sm font-medium" :class="d.status === 'revoked' ? 'text-(--ui-text-dimmed)' : 'text-(--ui-text-highlighted)'">
            {{ d.name }}
            <UBadge v-if="d.status === 'revoked'" color="neutral" variant="subtle" size="sm">{{ $t('admin.devices.revoked') }}</UBadge>
            <UBadge v-else-if="d.signed_in" color="success" variant="subtle" size="sm">{{ $t('admin.devices.signedIn') }}</UBadge>
          </p>
          <p class="truncate text-xs text-(--ui-text-muted)">
            {{ d.platform || '—' }} · {{ d.last_seen_at ? f.relative(d.last_seen_at) : $t('admin.devices.never') }}<template v-if="d.last_ip"> · {{ d.last_ip }}</template>
          </p>
        </div>
        <UButton
          v-if="d.status !== 'revoked' && !d.current && !locked"
          size="xs"
          color="neutral"
          variant="outline"
          icon="i-lucide-log-out"
          :loading="busy === d.id"
          :aria-label="$t('admin.devices.signOutNamed', { name: d.name })"
          @click="signOut(d)"
        >
          {{ $t('admin.devices.signOut') }}
        </UButton>
      </li>
    </ul>
  </section>
</template>
