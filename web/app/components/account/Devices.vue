<script setup lang="ts">
import type { Device } from '~/utils/types'

const { t, locale } = useI18n()
const api = useApi()
const toast = useToast()
const errorText = useErrorText()

const devices = ref<Device[] | null>(null)
const error = ref('')
const busy = ref<string | null>(null)

async function load() {
  try {
    const answer = await api.get<{ devices: Device[] }>('/account/devices')
    devices.value = answer.devices.filter((d) => d.status === 'active')
  } catch (e) {
    error.value = errorText(e)
  }
}
onMounted(load)

const others = computed(() => devices.value?.filter((d) => !d.current) ?? [])

function when(value: string | null) {
  if (!value) return ''
  const date = new Date(value.replace(' ', 'T'))
  return new Intl.DateTimeFormat(locale.value, { dateStyle: 'medium', timeStyle: 'short' }).format(date)
}

function icon(kind: Device['kind']) {
  return { browser: 'i-lucide-globe', mobile: 'i-lucide-smartphone', desktop: 'i-lucide-laptop', cli: 'i-lucide-terminal' }[kind]
}

async function revoke(device: Device) {
  busy.value = device.id
  try {
    await api.del(`/account/devices/${device.id}`)
    toast.add({ title: t('account.revoked'), color: 'success', icon: 'i-lucide-circle-check' })
    await load()
  } catch (e) {
    toast.add({ title: errorText(e), color: 'error', icon: 'i-lucide-circle-alert' })
  } finally {
    busy.value = null
  }
}

async function revokeOthers() {
  busy.value = 'all'
  try {
    await api.post('/account/devices/revoke-all', { include_current: false })
    toast.add({ title: t('account.revokedOthers'), color: 'success', icon: 'i-lucide-circle-check' })
    await load()
  } catch (e) {
    toast.add({ title: errorText(e), color: 'error', icon: 'i-lucide-circle-alert' })
  } finally {
    busy.value = null
  }
}
</script>

<template>
  <AccountSection :title="$t('account.devices')" :description="$t('account.devicesHelp')" wide>
    <UAlert v-if="error" color="error" variant="subtle" :title="error" />
    <div v-else-if="!devices" class="space-y-3">
      <USkeleton class="h-14 w-full" />
      <USkeleton class="h-14 w-full" />
    </div>
    <template v-else>
      <ul class="divide-y divide-(--ui-border)">
        <li v-for="device in devices" :key="device.id" class="flex items-center justify-between gap-4 py-3 first:pt-0">
          <div class="flex min-w-0 items-center gap-3">
            <div class="flex size-10 shrink-0 items-center justify-center rounded-lg bg-(--ui-bg-muted)">
              <UIcon :name="icon(device.kind)" class="size-5 text-(--ui-text-muted)" />
            </div>
            <div class="min-w-0">
              <p class="flex items-center gap-2 truncate text-sm font-medium text-(--ui-text-highlighted)">
                {{ device.name }}
                <UBadge v-if="device.current" :label="$t('account.thisDevice')" color="primary" variant="subtle" size="sm" />
              </p>
              <p class="truncate text-xs text-(--ui-text-muted)">
                {{ device.last_seen_at ? $t('account.lastSeen', { when: when(device.last_seen_at) }) : $t('account.signedInAt', { when: when(device.created_at) }) }}
              </p>
            </div>
          </div>
          <UButton v-if="!device.current" color="neutral" variant="outline" size="sm" :loading="busy === device.id" @click="revoke(device)">
            {{ $t('account.revoke') }}
          </UButton>
        </li>
      </ul>
      <p v-if="others.length === 0" class="mt-2 text-sm text-(--ui-text-muted)">{{ $t('account.noDevices') }}</p>
      <UButton v-else color="error" variant="soft" class="mt-4" icon="i-lucide-log-out" :loading="busy === 'all'" @click="revokeOthers">
        {{ $t('account.revokeOthers') }}
      </UButton>
    </template>
  </AccountSection>
</template>
