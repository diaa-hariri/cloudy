<script setup lang="ts">
// Library organisation (D-175): system albums kept current on the server. Off until the owner turns it on;
// turning it off keeps the albums and everything in them.
interface OrganizeAlbum { key: string; id: string; title: string; items: number }
interface OrganizeStatus { enabled: boolean; last_run: string | null; waiting: number; albums: OrganizeAlbum[] }

const { t } = useI18n()
const api = useApi()
const toast = useToast()
const errorText = useErrorText()
const f = useFormat()

const status = ref<OrganizeStatus | null>(null)
const busy = ref(false)

async function load() {
  try {
    status.value = await api.get<OrganizeStatus>('/lens/organize')
  } catch (e) {
    toast.add({ title: errorText(e), color: 'error', icon: 'i-lucide-circle-alert' })
  }
}
onMounted(load)

async function toggle(enabled: boolean) {
  busy.value = true
  try {
    status.value = await api.put<OrganizeStatus>('/lens/organize', { enabled })
    toast.add({ title: t(enabled ? 'account.organize.on' : 'account.organize.off'), color: 'success', icon: 'i-lucide-circle-check' })
  } catch (e) {
    toast.add({ title: errorText(e), color: 'error', icon: 'i-lucide-circle-alert' })
  } finally {
    busy.value = false
  }
}

async function runNow() {
  busy.value = true
  try {
    await api.post('/lens/organize/run', {})
    toast.add({ title: t('account.organize.scheduled'), color: 'success', icon: 'i-lucide-circle-check' })
  } catch (e) {
    toast.add({ title: errorText(e), color: 'error', icon: 'i-lucide-circle-alert' })
  } finally {
    busy.value = false
  }
}
</script>

<template>
  <fieldset class="space-y-3" aria-describedby="organize-hint">
    <legend class="text-sm font-medium text-(--ui-text-highlighted)">{{ $t('account.organize.title') }}</legend>
    <USwitch
      :model-value="status?.enabled ?? false"
      :disabled="!status || busy"
      :label="$t('account.organize.label')"
      :description="$t('account.organize.hint')"
      @update:model-value="toggle"
    />
    <p id="organize-hint" class="text-xs text-(--ui-text-muted)">{{ $t('account.organize.privacy') }}</p>
    <template v-if="status?.enabled">
      <p class="text-sm text-(--ui-text-muted)">
        {{ status.last_run ? $t('account.organize.lastRun', { when: f.brief(status.last_run) }) : $t('account.organize.never') }}
        <template v-if="status.waiting"> · {{ $t('account.organize.waiting', status.waiting) }}</template>
      </p>
      <ul v-if="status.albums.length" class="divide-y divide-(--ui-border) rounded-md border border-(--ui-border)">
        <li v-for="a in status.albums" :key="a.id" class="flex items-center justify-between gap-3 px-3 py-2 text-sm">
          <NuxtLink :to="`/lens/albums/${a.id}`" class="truncate text-(--ui-text-highlighted) hover:underline">{{ a.title }}</NuxtLink>
          <span class="shrink-0 tabular-nums text-(--ui-text-muted)">{{ $t('account.organize.items', a.items) }}</span>
        </li>
      </ul>
      <UButton :loading="busy" variant="outline" icon="i-lucide-wand-sparkles" :label="$t('account.organize.runNow')" @click="runNow" />
    </template>
  </fieldset>
</template>
