<script setup lang="ts">
import type { ShareLink, ShareTarget } from '~/utils/types'

// Share links of one item: who has a link, until when, with or without password or download; create,
// copy and revoke. Links open without an account, only where Cloudy is reachable (local network, Tailscale).
const props = defineProps<{ type: ShareTarget; id: string }>()
const links = useLinks()
const toast = useToast()
const errorText = useErrorText()
const f = useFormat()
const { t } = useI18n()

const list = ref<ShareLink[] | null>(null)
const creating = ref(false)
const busy = ref(false)
const expiry = ref<'never' | '1' | '7' | '30'>('7')
const password = ref('')
const allowDownload = ref(true)

async function load() {
  list.value = (await links.list({ type: props.type, id: props.id }).catch(() => ({ links: [] }))).links.filter((l) => l.status !== 'revoked')
}
onMounted(load)

const expiries = computed(() => [
  { label: t('shareLinks.expiry.1'), value: '1' },
  { label: t('shareLinks.expiry.7'), value: '7' },
  { label: t('shareLinks.expiry.30'), value: '30' },
  { label: t('shareLinks.expiry.never'), value: 'never' },
])

async function create() {
  busy.value = true
  try {
    const expires_at = expiry.value === 'never' ? null : new Date(Date.now() + Number(expiry.value) * 86400_000).toISOString()
    const link = await links.create({ target_type: props.type, target_id: props.id, expires_at, password: password.value || undefined, allow_download: allowDownload.value })
    creating.value = false
    password.value = ''
    await load()
    await copy(link)
  } catch (e) {
    toast.add({ title: errorText(e), color: 'error' })
  } finally {
    busy.value = false
  }
}
async function copy(link: ShareLink) {
  if (!link.url) return
  try {
    await navigator.clipboard.writeText(links.absolute(link.url))
    toast.add({ title: t('shareLinks.copied'), color: 'success' })
  } catch {
    toast.add({ title: links.absolute(link.url), color: 'neutral' })
  }
}
async function revoke(link: ShareLink) {
  try {
    await links.revoke(link.id)
    toast.add({ title: t('shareLinks.revoked'), color: 'success' })
    await load()
  } catch (e) {
    toast.add({ title: errorText(e), color: 'error' })
  }
}
</script>

<template>
  <section class="space-y-3" :aria-label="$t('shareLinks.title')">
    <div class="flex items-center gap-2">
      <h3 class="me-auto flex items-center gap-2 text-sm font-semibold text-(--ui-text-highlighted)"><UIcon name="i-lucide-link" class="size-4" />{{ $t('shareLinks.title') }}</h3>
      <UButton v-if="!creating" size="sm" icon="i-lucide-plus" color="neutral" variant="outline" @click="creating = true">{{ $t('shareLinks.create') }}</UButton>
    </div>
    <form v-if="creating" class="space-y-3 rounded-lg bg-(--ui-bg-elevated)/60 p-3" @submit.prevent="create">
      <div class="grid gap-3 sm:grid-cols-2">
        <UFormField :label="$t('shareLinks.expires')"><USelect v-model="expiry" :items="expiries" class="w-full" /></UFormField>
        <UFormField :label="$t('shareLinks.password')" :hint="$t('shareLinks.optional')"><UInput v-model="password" type="password" autocomplete="new-password" minlength="4" class="w-full" /></UFormField>
      </div>
      <USwitch v-model="allowDownload" :label="$t('shareLinks.allowDownload')" :description="$t('shareLinks.allowDownloadHint')" />
      <div class="flex justify-end gap-2">
        <UButton color="neutral" variant="ghost" @click="creating = false">{{ $t('common.cancel') }}</UButton>
        <UButton type="submit" icon="i-lucide-link" :loading="busy">{{ $t('shareLinks.createCopy') }}</UButton>
      </div>
    </form>
    <p v-if="list && !list.length && !creating" class="text-sm text-(--ui-text-muted)">{{ $t('shareLinks.none') }}</p>
    <ul v-else-if="list" class="divide-y divide-(--ui-border)">
      <li v-for="l in list" :key="l.id" class="flex items-center gap-3 py-2.5">
        <UIcon :name="l.password ? 'i-lucide-lock' : 'i-lucide-link'" class="size-4 shrink-0 text-(--ui-text-muted)" />
        <div class="min-w-0 flex-1 text-sm">
          <p class="flex flex-wrap items-center gap-x-2">
            <span>{{ l.expires_at ? $t('shareLinks.until', { date: f.date(l.expires_at) }) : $t('shareLinks.noExpiry') }}</span>
            <UBadge v-if="l.status === 'expired'" color="warning" variant="subtle" size="sm">{{ $t('shareLinks.expired') }}</UBadge>
            <UBadge v-if="!l.allow_download" color="neutral" variant="subtle" size="sm">{{ $t('shareLinks.viewOnly') }}</UBadge>
          </p>
          <p class="text-xs text-(--ui-text-muted)">{{ $t('shareLinks.visits', l.visits) }}<template v-if="l.last_access_at"> · {{ f.relative(l.last_access_at) }}</template></p>
        </div>
        <UButton v-if="l.status === 'active' && l.url" size="xs" icon="i-lucide-copy" color="neutral" variant="outline" :aria-label="$t('shareLinks.copy')" @click="copy(l)">{{ $t('shareLinks.copy') }}</UButton>
        <UButton size="xs" icon="i-lucide-link-2-off" color="error" variant="ghost" :aria-label="$t('shareLinks.revoke')" @click="revoke(l)" />
      </li>
    </ul>
    <p class="flex gap-2 text-xs text-(--ui-text-muted)"><UIcon name="i-lucide-house-wifi" class="size-4 shrink-0" />{{ $t('shareLinks.reach') }}</p>
  </section>
</template>
