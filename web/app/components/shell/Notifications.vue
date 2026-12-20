<script setup lang="ts">
import { intlLocale } from '~~/i18n/plurals'
import type { CloudyNotification, NotificationCategory } from '~/utils/types'

// The bell of the top bar and the notification centre (design 08-notifications): newest first, unread
// ones tinted with a dot, an action that opens the related page (and marks it read), mark all as read,
// load more, and a link to the notification settings. Texts come from the locale files by kind; the
// server's English text is the fallback for kinds this version does not know yet.
const { t, te, locale } = useI18n()
const n = useNotifications()
const { notifications: open } = useShellDialogs()
const toast = useToast()
const loading = ref(false)

onMounted(startRealtime)
watch(open, async (v) => {
  if (v && !n.items.value) {
    loading.value = true
    await n.load().catch(() => toast.add({ color: 'error', title: t('common.loadFailed') }))
    loading.value = false
  }
})

const STYLE: Record<NotificationCategory, [string, string]> = {
  transfers: ['i-lucide-cloud-check', 'bg-(--tint-ok) text-(--fg-ok)'],
  sharing: ['i-lucide-users-round', 'bg-(--tint-vio) text-(--fg-vio)'],
  memories: ['i-lucide-sparkles', 'bg-(--tint-mem) text-(--fg-mem)'],
  processing: ['i-lucide-loader', 'bg-(--tint-info) text-(--fg-info)'],
  storage: ['i-lucide-hard-drive', 'bg-(--tint-mem) text-(--fg-mem)'],
  security: ['i-lucide-shield', 'bg-(--tint-err) text-(--fg-err)'],
  system: ['i-lucide-settings', 'bg-(--tint-info) text-(--fg-info)'],
  lists: ['i-lucide-shopping-basket', 'bg-(--cloudy-basket-tint) text-(--cloudy-basket-on-tint)'],
  appointments: ['i-lucide-calendar-clock', 'bg-(--cloudy-agenda-tint) text-(--cloudy-agenda-on-tint)'],
  reminders: ['i-lucide-hourglass', 'bg-(--cloudy-tempo-tint) text-(--cloudy-tempo-on-tint)'],
}

function key(item: CloudyNotification) {
  return 'notifications.kinds.' + item.kind.replace(/\./g, '_')
}
// Dates travel as values (D-190): an appointment's `start` (an instant with its zone) and a due date are
// written here in the reader's language.
const moments = useMoments()
function params(item: CloudyNotification) {
  const p: Record<string, unknown> = { ...item.params }
  if (typeof p.start === 'string' && p.start) p.start = p.all_day ? moments.day(p.start.slice(0, 10)) : moments.instant(p.start, String(p.zone || ''))
  if (typeof p.due === 'string' && p.due) p.due = moments.day(p.due)
  if (p.amount) p.amount = moments.money(Number(p.amount), String(p.currency || ''))
  return p
}
function title(item: CloudyNotification) {
  return te(key(item) + '.title') ? t(key(item) + '.title', params(item)) : item.title
}
function body(item: CloudyNotification) {
  const count = Number(item.params.count ?? item.params.days ?? item.count)
  return te(key(item) + '.body') ? t(key(item) + '.body', { ...params(item), count }, count) : item.body
}
function action(item: CloudyNotification) {
  return te(key(item) + '.action') ? t(key(item) + '.action') : t('notifications.open')
}

function when(iso: string) {
  const d = new Date(iso)
  const now = new Date()
  const same = d.toDateString() === now.toDateString()
  const y = new Date(now)
  y.setDate(now.getDate() - 1)
  if (same) return d.toLocaleTimeString(locale.value, { hour: '2-digit', minute: '2-digit' })
  if (d.toDateString() === y.toDateString()) return t('notifications.yesterday')
  return d.toLocaleDateString(intlLocale(locale.value), { day: 'numeric', month: 'short' })
}

async function follow(item: CloudyNotification) {
  open.value = false
  await n.setRead(item).catch(() => {})
  if (item.link) await navigateTo(item.link)
}
async function toggleRead(item: CloudyNotification) {
  await n.setRead(item, !item.read).catch(() => toast.add({ color: 'error', title: t('common.failed') }))
}
async function remove(item: CloudyNotification) {
  await n.remove(item).catch(() => toast.add({ color: 'error', title: t('common.failed') }))
}
async function readAll() {
  await n.readAll().catch(() => toast.add({ color: 'error', title: t('common.failed') }))
}
async function more() {
  loading.value = true
  await n.load(true).catch(() => {})
  loading.value = false
}
</script>

<template>
  <UPopover v-model:open="open" :content="{ align: 'end', sideOffset: 10 }" :ui="{ content: 'w-[min(420px,calc(100vw-1.5rem))] rounded-[24px] p-0 shadow-[var(--cloudy-shadow-sheet)]' }">
    <button
      type="button"
      class="relative flex size-11 items-center justify-center rounded-control border border-(--ui-border) bg-(--ui-bg) text-(--ui-text) transition-colors hover:bg-(--ui-bg-elevated)"
      :aria-label="n.unread.value ? $t('notifications.bellUnread', { count: n.unread.value }) : $t('notifications.title')"
    >
      <UIcon name="i-lucide-bell" class="size-5" />
      <span
        v-if="n.unread.value"
        class="absolute -end-1.5 -top-1.5 flex h-5 min-w-5 items-center justify-center rounded-full bg-(--cloudy-badge) px-1 text-[11px] font-semibold tabular-nums text-white ring-2 ring-(--ui-bg)"
        aria-hidden="true"
      >{{ n.unread.value > 99 ? '99+' : n.unread.value }}</span>
    </button>

    <template #content>
      <section class="flex max-h-[min(640px,calc(100dvh-110px))] flex-col" :aria-label="$t('notifications.title')">
        <header class="flex items-start justify-between gap-3 px-5 pb-3 pt-5">
          <div>
            <h2 class="font-title text-[22px] font-semibold text-(--ui-text-highlighted)">{{ $t('notifications.title') }}</h2>
            <p class="text-sm text-(--ui-text-muted)" aria-live="polite">{{ $t('notifications.unread', { count: n.unread.value }, n.unread.value) }}</p>
          </div>
          <UButton v-if="n.unread.value" color="neutral" variant="soft" class="rounded-full" @click="readAll">{{ $t('notifications.readAll') }}</UButton>
        </header>

        <div class="min-h-0 flex-1 overflow-y-auto px-3 pb-2">
          <div v-if="loading && !n.items.value" class="space-y-2 p-2"><USkeleton v-for="i in 3" :key="i" class="h-20 rounded-2xl" /></div>
          <div v-else-if="n.items.value && !n.items.value.length" class="flex flex-col items-center gap-2 px-6 py-12 text-center">
            <span class="flex size-12 items-center justify-center rounded-2xl bg-(--ui-bg-elevated)"><UIcon name="i-lucide-bell-off" class="size-6 text-(--cloudy-icon)" /></span>
            <p class="font-medium text-(--ui-text-highlighted)">{{ $t('notifications.emptyTitle') }}</p>
            <p class="text-sm text-(--ui-text-muted)">{{ $t('notifications.emptyText') }}</p>
          </div>
          <ul v-else class="flex flex-col gap-1.5">
            <li
              v-for="item in n.items.value"
              :key="item.id"
              class="group relative flex gap-3 rounded-2xl p-3.5"
              :class="item.read ? 'hover:bg-(--ui-bg-muted)' : 'bg-(--ui-bg-elevated)'"
            >
              <span class="flex size-10 shrink-0 items-center justify-center rounded-control" :class="STYLE[item.category]?.[1]" aria-hidden="true">
                <UIcon :name="STYLE[item.category]?.[0] ?? 'i-lucide-bell'" class="size-5" />
              </span>
              <div class="min-w-0 flex-1">
                <div class="flex items-baseline justify-between gap-2">
                  <p class="font-medium text-(--ui-text-highlighted)">
                    <span v-if="!item.read" class="sr-only">{{ $t('notifications.unreadItem') }}</span>{{ title(item) }}
                  </p>
                  <time :datetime="item.updated_at" class="shrink-0 text-xs text-(--ui-text-muted)">{{ when(item.updated_at) }}</time>
                </div>
                <p class="mt-0.5 text-sm text-(--ui-text-muted)">{{ body(item) }}</p>
                <div class="mt-2 flex flex-wrap items-center gap-1">
                  <UButton v-if="item.link" size="sm" color="neutral" variant="ghost" class="-ms-2.5 font-semibold" @click="follow(item)">{{ action(item) }}</UButton>
                  <UButton size="sm" color="neutral" variant="ghost" class="text-(--ui-text-muted) opacity-100 sm:opacity-0 sm:group-hover:opacity-100 sm:focus-visible:opacity-100" @click="toggleRead(item)">
                    {{ item.read ? $t('notifications.markUnread') : $t('notifications.markRead') }}
                  </UButton>
                  <UButton size="sm" color="neutral" variant="ghost" icon="i-lucide-x" class="ms-auto text-(--ui-text-muted) opacity-100 sm:opacity-0 sm:group-hover:opacity-100 sm:focus-visible:opacity-100" :aria-label="$t('notifications.delete')" @click="remove(item)" />
                </div>
              </div>
              <span v-if="!item.read" class="absolute end-3 top-3 size-2 rounded-full bg-(--cloudy-lens-fill)" aria-hidden="true" />
            </li>
          </ul>
          <div v-if="n.next.value" class="flex justify-center py-2">
            <UButton color="neutral" variant="ghost" :loading="loading" @click="more">{{ $t('notifications.more') }}</UButton>
          </div>
        </div>

        <footer class="border-t border-(--ui-border) px-5 py-3">
          <NuxtLink to="/account?tab=notifications" class="inline-flex items-center gap-2 text-sm font-medium text-(--ui-text-muted) hover:text-(--ui-text-highlighted)" @click="open = false">
            <UIcon name="i-lucide-settings-2" class="size-4" />{{ $t('notifications.settings') }}
          </NuxtLink>
        </footer>
      </section>
    </template>
  </UPopover>
</template>
