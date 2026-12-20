<script setup lang="ts">
import type { AppId, AppStatus } from '~/utils/types'

const props = defineProps<{ app: AppId }>()
const { t } = useI18n()
const name = computed(() => t(`apps.${props.app}.name`))
useHead({ title: name })

const { session, load: reloadSession } = useSession()
const api = useApi()
const toast = useToast()
const errorText = useErrorText()
const status = ref<AppStatus | null>(null)
const failed = ref(false)
const allowed = computed(() => session.value?.apps[props.app] === true)
// D-189: turned off for the whole server (data kept), or not installed on this server at all.
const states = computed(() => session.value?.app_states)
const off = computed(() => states.value?.[props.app] === false)
const missing = computed(() => !!states.value && !(props.app in states.value))
const turningOn = ref(false)
async function turnOn() {
  turningOn.value = true
  try {
    await api.put(`/admin/apps/${props.app}`, { enabled: true })
    await reloadSession()
  } catch (e) {
    toast.add({ title: errorText(e), color: 'error' })
  } finally {
    turningOn.value = false
  }
}

onMounted(async () => {
  if (!allowed.value || off.value) return
  try {
    status.value = await api.get<AppStatus>(`/${props.app}/status`)
  } catch {
    failed.value = true
  }
})

const view = computed(() => {
  if (missing.value) return { icon: 'i-lucide-package-x', title: t('apps.missingTitle', { app: name.value }), body: t('apps.missingBody') }
  if (off.value) return { icon: 'i-lucide-power', title: t('apps.offTitle', { app: name.value }), body: t('apps.offBody') }
  if (!allowed.value) return { icon: 'i-lucide-lock', title: t('apps.noAccessTitle', { app: name.value }), body: t('apps.noAccessBody') }
  if (failed.value) return { icon: 'i-lucide-cloud-off', title: t('common.unavailable'), body: '' }
  if (status.value?.blocked_by === 'storage') return { icon: 'i-lucide-hard-drive', title: t('apps.storageTitle'), body: t('apps.storageBody', { app: name.value }) }
  return { icon: 'i-lucide-hourglass', title: t('apps.notBuiltTitle', { app: name.value }), body: t('apps.notBuiltBody', { app: name.value }) }
})
</script>

<template>
  <div class="mx-auto max-w-lg py-10 text-center">
    <img :src="`/brand/${app}.svg`" alt="" width="72" height="72" class="mx-auto size-18 rounded-[22%]" :class="off || missing ? 'opacity-60 grayscale' : ''">
    <div v-if="!status && !failed && allowed && !off" class="mt-8 flex justify-center" role="status">
      <UIcon name="i-lucide-loader-circle" class="size-6 animate-spin text-(--ui-text-muted)" />
      <span class="sr-only">{{ $t('common.loading') }}</span>
    </div>
    <template v-else>
      <h1 class="mt-6 text-2xl font-semibold text-(--ui-text-highlighted)">{{ view.title }}</h1>
      <p v-if="view.body" class="mt-2 text-(--ui-text-muted)">{{ view.body }}</p>
      <p v-if="off && !session?.admin" class="mt-3 text-sm text-(--ui-text-dimmed)">{{ $t('apps.offAskAdmin') }}</p>
    </template>
    <div class="mt-8 flex flex-col items-center gap-2">
      <UButton v-if="off && session?.admin" color="neutral" :loading="turningOn" @click="turnOn">{{ $t('apps.turnOn', { app: name }) }}</UButton>
      <UButton to="/" color="neutral" variant="outline" icon="i-lucide-arrow-left" :ui="{ leadingIcon: 'rtl:-scale-x-100' }">
        {{ $t('apps.backToApps') }}
      </UButton>
    </div>
  </div>
</template>
