<script setup lang="ts">
import { APP_ORDER } from '~/utils/types'
import type { NavItem, Space } from '~/utils/types'

// The shell's left column (design "Clarté", 280 px): space brand and theme button, the space switcher, the
// space's navigation in titled groups, the storage card and the account card. Used as the desktop sidebar
// and inside the mobile drawer.
const props = defineProps<{ space: Space; title: string; items: NavItem[] }>()
const route = useRoute()
const { t } = useI18n()
const { session } = useSession()
const colorMode = useColorMode()
const { usage, refresh } = useStorageUsage()
const f = useFormat()
onMounted(() => {
  if (!usage.value) refresh()
})

const brand = computed(() => (props.space === 'home' || props.space === 'admin' ? 'cloudy' : props.space))
const accent = computed(() => ({
  lens: 'var(--cloudy-lens-fill)', drive: 'var(--cloudy-drive-fill)', basket: 'var(--cloudy-basket)', agenda: 'var(--cloudy-agenda)',
  tempo: 'var(--cloudy-tempo)', home: 'var(--cloudy-accent)', admin: 'var(--cloudy-accent)',
})[props.space])

const spaces = computed(() => [
  { id: 'home', to: '/', label: t('shell.home'), icon: '/brand/cloudy-small.svg' },
  ...APP_ORDER
    .filter((id) => session.value?.apps[id])
    .map((id) => ({ id, to: '/' + id, label: t(`apps.${id}.name`), icon: `/brand/${id}-small.svg` })),
])
// Up to three entries side by side; beyond, icon above a short label so six still fit 280 px (design 04).
const stacked = computed(() => spaces.value.length > 3)

const active = (item: NavItem) => isActive(item, route.path)

// Items in groups: a new group starts at every item that names a section.
const groups = computed(() => {
  const out: { title?: string; items: NavItem[] }[] = []
  for (const item of props.items) {
    if (item.section || !out.length) out.push({ title: item.section, items: [] })
    out[out.length - 1]!.items.push(item)
  }
  return out
})

const dark = computed(() => colorMode.value === 'dark')
function toggleTheme() {
  colorMode.preference = dark.value ? 'light' : 'dark'
}

// The storage card: the account's total in Cloudy's own space and Administration; in Lens and Drive, the
// app's share (its trash included) next to the account's total. There is one quota, the account's: an
// app's share is never shown as a quota of its own. The bar is the quota when there is one, otherwise the
// account's total; in an app it shows the app's share and, lighter, the other apps'.
const appSpace = computed(() => (props.space === 'lens' || props.space === 'drive' ? props.space : null))
const card = computed(() => {
  const u = usage.value
  if (!u) return null
  const scale = u.quota_bytes || Math.max(1, u.used_bytes)
  const pct = (v: number) => Math.min(100, (v / scale) * 100)
  // Without the split (not computed in time, D-166) the card shows the account's total.
  const app = u.by_app && !u.by_app.unavailable ? appSpace.value : null
  const mine = app ? (u.by_app?.[app] ?? 0) : u.used_bytes
  return {
    title: app === 'lens' ? t('launcher.storageLens') : app === 'drive' ? t('launcher.storageDrive') : t('launcher.storage'),
    value: app ? f.bytes(mine) : t('launcher.used', { used: f.bytes(mine) }),
    mine: u.quota_bytes || app ? Math.max(mine ? 2 : 0, pct(mine)) : 100,
    rest: app ? pct(Math.max(0, u.used_bytes - mine)) : 0,
    line: app
      ? u.quota_bytes ? t('launcher.accountUsedOf', { used: f.bytes(u.used_bytes), quota: f.bytes(u.quota_bytes) }) : t('launcher.accountUsed', { used: f.bytes(u.used_bytes) })
      : u.summary ? t('launcher.availableNow', { size: f.bytes(u.summary.account.available_bytes) })
        : u.quota_bytes ? t('launcher.usedOf', { used: f.bytes(u.used_bytes), quota: f.bytes(u.quota_bytes) }) : t('launcher.unlimited'),
  }
})
</script>

<template>
  <div class="flex h-full flex-col gap-4 px-4 pb-4 pt-5">
    <div class="flex items-center justify-between ps-2">
      <NuxtLink :to="brand === 'cloudy' ? '/' : '/' + brand" class="rounded-lg" :aria-label="brand === 'cloudy' ? $t('shell.home') : $t(`apps.${brand}.name`)">
        <img :src="`/brand/word-${brand}.svg`" alt="" width="112" height="40" class="h-9 w-auto dark:hidden">
        <img :src="`/brand/word-${brand}-dark.svg`" alt="" width="112" height="40" class="hidden h-9 w-auto dark:block">
      </NuxtLink>
      <UTooltip :text="dark ? $t('shell.themeLight') : $t('shell.themeDark')">
        <UButton :icon="dark ? 'i-lucide-sun' : 'i-lucide-moon'" color="neutral" variant="ghost" :aria-label="dark ? $t('shell.themeLight') : $t('shell.themeDark')" @click="toggleTheme" />
      </UTooltip>
    </div>

    <nav v-if="spaces.length > 1" class="flex gap-1 rounded-[14px] bg-(--ui-bg-elevated) p-1" :aria-label="$t('shell.spaces')">
      <NuxtLink
        v-for="s in spaces"
        :key="s.id"
        :to="s.to"
        class="flex min-w-0 flex-1 items-center justify-center rounded-[10px] font-medium transition-colors"
        :class="[
          stacked ? 'flex-col gap-0.5 px-0 py-1.5 text-[10px] tracking-[-0.01em]' : 'gap-1.5 px-2 py-1.5 text-[13px]',
          space === s.id ? 'bg-(--ui-bg) text-(--ui-text-highlighted) shadow-sm' : 'text-(--ui-text-muted) hover:text-(--ui-text-highlighted)',
        ]"
        :aria-current="space === s.id ? 'page' : undefined"
      >
        <img :src="s.icon" alt="" width="18" height="18" class="size-[18px] shrink-0">
        <span class="max-w-full truncate">{{ s.label }}</span>
      </NuxtLink>
    </nav>

    <nav class="-mx-1 flex min-h-0 flex-1 flex-col gap-4 overflow-y-auto px-1" :aria-label="title">
      <div v-for="(g, gi) in groups" :key="gi" class="flex flex-col gap-0.5">
        <p v-if="g.title" class="px-3.5 pb-1.5 text-[11.5px] font-semibold uppercase tracking-[0.08em] text-(--ui-text-dimmed)">{{ g.title }}</p>
        <NuxtLink
          v-for="item in g.items"
          :key="item.to"
          :to="item.to"
          class="group flex min-h-11 items-center gap-3 rounded-control px-3.5 text-[15px] transition-colors"
          :class="active(item) ? 'bg-(--ui-primary) font-medium text-(--ui-text-inverted) shadow-[0_6px_16px_var(--cloudy-shadow)]' : 'text-(--ui-text) hover:bg-(--ui-bg-elevated)'"
          :aria-current="active(item) ? 'page' : undefined"
        >
          <UIcon :name="item.icon" class="size-5 shrink-0" :class="active(item) ? '' : 'text-(--cloudy-icon)'" />
          <span class="flex-1 truncate">{{ item.label }}</span>
          <span
            v-if="item.badge"
            class="text-[13px] tabular-nums"
            :class="item.alert && !active(item) ? 'rounded-full bg-(--tint-err) px-2 py-px text-xs font-semibold text-(--fg-err)' : active(item) ? 'opacity-80' : 'text-(--ui-text-dimmed)'"
          >{{ item.badge }}</span>
          <span v-if="active(item)" class="size-1.5 shrink-0 rounded-full" :style="{ background: accent }" aria-hidden="true" />
        </NuxtLink>
      </div>
      <slot />
    </nav>

    <NuxtLink
      v-if="usage && card"
      to="/storage"
      class="block rounded-2xl bg-(--ui-bg-elevated) px-3.5 py-3 text-sm transition-colors hover:bg-(--ui-bg-accented)"
      data-testid="storage-card"
    >
      <span class="flex items-baseline justify-between gap-2">
        <span class="font-medium text-(--ui-text-highlighted)">{{ card.title }}</span>
        <span class="tabular-nums text-(--ui-text-muted)">{{ card.value }}</span>
      </span>
      <span class="mt-2 flex h-1.5 overflow-hidden rounded-full bg-(--ui-bg-accented)" aria-hidden="true">
        <span class="block h-full rounded-full bg-(image:--cloudy-brand-gradient)" :style="{ width: card.mine + '%' }" />
        <span v-if="card.rest" class="block h-full bg-(--ui-border-accented)" :style="{ width: card.rest + '%' }" />
      </span>
      <span class="mt-1.5 block text-[13px] text-(--ui-text-muted)">{{ card.line }}</span>
      <span v-if="usage.cleanup?.bytes && !appSpace" class="mt-0.5 block text-[13px] text-(--ui-text-dimmed)">
        {{ $t('launcher.cleanup', { size: f.bytes(usage.cleanup.bytes) }) }}
      </span>
    </NuxtLink>

    <ShellAccountMenu />
  </div>
</template>
