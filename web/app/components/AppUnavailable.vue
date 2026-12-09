<script setup lang="ts">
import type { AppId, AppStatus } from '~/utils/types'

const props = defineProps<{ app: AppId }>()
const { t } = useI18n()
const name = computed(() => t(`apps.${props.app}.name`))
useHead({ title: name })

const { session } = useSession()
const api = useApi()
const status = ref<AppStatus | null>(null)
const failed = ref(false)
const allowed = computed(() => session.value?.apps[props.app] === true)

onMounted(async () => {
  if (!allowed.value) return
  try {
    status.value = await api.get<AppStatus>(`/${props.app}/status`)
  } catch {
    failed.value = true
  }
})

const view = computed(() => {
  if (!allowed.value) return { icon: 'i-lucide-lock', title: t('apps.noAccessTitle', { app: name.value }), body: t('apps.noAccessBody') }
  if (failed.value) return { icon: 'i-lucide-cloud-off', title: t('common.unavailable'), body: '' }
  if (status.value?.blocked_by === 'storage') return { icon: 'i-lucide-hard-drive', title: t('apps.storageTitle'), body: t('apps.storageBody', { app: name.value }) }
  return { icon: 'i-lucide-hammer', title: t('apps.notBuiltTitle', { app: name.value }), body: t('apps.notBuiltBody', { app: name.value }) }
})
</script>

<template>
  <div class="mx-auto max-w-lg py-10 text-center">
    <img :src="`/brand/${app}.svg`" alt="" width="72" height="72" class="mx-auto size-18 rounded-[22%]">
    <div v-if="!status && !failed && allowed" class="mt-8 flex justify-center" role="status">
      <UIcon name="i-lucide-loader-circle" class="size-6 animate-spin text-(--ui-text-muted)" />
      <span class="sr-only">{{ $t('common.loading') }}</span>
    </div>
    <template v-else>
      <h1 class="mt-6 text-2xl font-semibold text-(--ui-text-highlighted)">{{ view.title }}</h1>
      <p v-if="view.body" class="mt-2 text-(--ui-text-muted)">{{ view.body }}</p>
    </template>
    <UButton to="/" color="neutral" variant="outline" class="mt-8" icon="i-lucide-arrow-left" :ui="{ leadingIcon: 'rtl:-scale-x-100' }">
      {{ $t('apps.backToApps') }}
    </UButton>
  </div>
</template>
