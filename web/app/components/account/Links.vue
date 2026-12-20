<script setup lang="ts">
import type { ShareLink } from '~/utils/types'

// All of the person's share links, newest first: open the item, copy, revoke.
const links = useLinks()
const toast = useToast()
const errorText = useErrorText()
const f = useFormat()
const { t } = useI18n()
const list = ref<ShareLink[] | null>(null)
const showRevoked = ref(false)
async function load() {
  list.value = (await links.list().catch(() => ({ links: [] }))).links
}
onMounted(load)
const shown = computed(() => (list.value ?? []).filter((l) => showRevoked.value || l.status !== 'revoked'))
const where = (l: ShareLink) => t(l.target_type === 'drive_node' ? 'apps.drive.name' : 'apps.lens.name')
const icon = (l: ShareLink) => (l.target_type === 'drive_node' ? 'i-lucide-folder' : l.target_type === 'lens_album' ? 'i-lucide-book-image' : 'i-lucide-image')
async function copy(l: ShareLink) {
  if (!l.url) return
  await navigator.clipboard.writeText(links.absolute(l.url)).catch(() => {})
  toast.add({ title: t('shareLinks.copied'), color: 'success' })
}
async function revoke(l: ShareLink) {
  try {
    await links.revoke(l.id)
    await load()
  } catch (e) {
    toast.add({ title: errorText(e), color: 'error' })
  }
}
</script>

<template>
  <AccountSection :title="$t('shareLinks.title')" :description="$t('shareLinks.accountHelp')" wide>
    <USwitch v-model="showRevoked" :label="$t('shareLinks.showRevoked')" class="mb-3" />
    <div v-if="!list" class="space-y-2"><USkeleton class="h-12" /><USkeleton class="h-12" /></div>
    <p v-else-if="!shown.length" class="text-sm text-(--ui-text-muted)">{{ $t('shareLinks.noneAtAll') }}</p>
    <ul v-else class="divide-y divide-(--ui-border)">
      <li v-for="l in shown" :key="l.id" class="flex items-center gap-3 py-3">
        <UIcon :name="icon(l)" class="size-5 shrink-0 text-(--ui-text-muted)" />
        <div class="min-w-0 flex-1">
          <p class="flex flex-wrap items-center gap-2 text-sm font-medium" :class="l.status === 'revoked' ? 'text-(--ui-text-dimmed)' : 'text-(--ui-text-highlighted)'">
            <span class="truncate">{{ l.title }}</span>
            <UBadge color="neutral" variant="subtle" size="sm">{{ where(l) }}</UBadge>
            <UBadge v-if="l.status !== 'active'" :color="l.status === 'expired' ? 'warning' : 'neutral'" variant="subtle" size="sm">{{ $t(`shareLinks.${l.status}`) }}</UBadge>
            <UIcon v-if="l.password" name="i-lucide-lock" class="size-3.5 text-(--ui-text-muted)" :aria-label="$t('shareLinks.password')" />
          </p>
          <p class="text-xs text-(--ui-text-muted)">
            {{ l.expires_at ? $t('shareLinks.until', { date: f.date(l.expires_at) }) : $t('shareLinks.noExpiry') }} · {{ $t('shareLinks.visits', l.visits) }}
          </p>
        </div>
        <template v-if="l.status === 'active'">
          <UButton size="xs" icon="i-lucide-copy" color="neutral" variant="outline" @click="copy(l)">{{ $t('shareLinks.copy') }}</UButton>
          <UButton size="xs" icon="i-lucide-link-2-off" color="error" variant="ghost" :aria-label="$t('shareLinks.revoke')" @click="revoke(l)" />
        </template>
      </li>
    </ul>
  </AccountSection>
</template>
