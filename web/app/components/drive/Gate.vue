<script setup lang="ts">
import type { AppStatus } from '~/utils/types'

// Shows Drive only when the account may use it and its storage is ready; otherwise the reason.
const { session } = useSession()
const api = useApi()
const splash = useSplash()
const status = useState<AppStatus | null>('drive-status', () => null)
const checked = ref(!!status.value?.ready)
const allowed = computed(() => session.value?.apps.drive === true)
// Watches access too: an app turned back on (D-189) loads without reloading the page.
watch(
  () => [session.value, allowed.value] as const,
  async ([s]) => {
    if (!s || (checked.value && (status.value || !allowed.value))) return
    if (allowed.value) status.value = await splash.block(api.get<AppStatus>('/drive/status').catch(() => null))
    checked.value = true
  },
  { immediate: true },
)
</script>

<template>
  <slot v-if="allowed && status?.ready" />
  <main v-else-if="checked" id="main" class="px-4 py-10"><AppUnavailable app="drive" /></main>
  <div v-else class="flex justify-center py-16" role="status">
    <UIcon name="i-lucide-loader-circle" class="size-6 animate-spin text-(--ui-text-muted)" />
    <span class="sr-only">{{ $t('common.loading') }}</span>
  </div>
</template>
