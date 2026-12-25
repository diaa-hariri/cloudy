<script setup lang="ts">
// The question at sign-out is a second root: the caller's class (hidden on wide screens) goes to the menu itself.
defineOptions({ inheritAttrs: false })
import type { Account, Theme } from '~/utils/types'

// The account card at the bottom of the sidebar and its menu (design 07-menu-compte): theme, settings,
// administration, help and shortcuts, sign out. The theme is saved to the account so every device follows it.
const { t } = useI18n()
const { session, signOut } = useSession()
const colorMode = useColorMode()
const api = useApi()
const toast = useToast()
const { help } = useShellDialogs()
// `compact`: the avatar alone (the phone top bar, design 05-web-mobile).
defineProps<{ compact?: boolean }>()
const open = ref(false)

const initials = computed(() =>
  (session.value?.user.full_name || session.value?.user.email || '?')
    .split(/\s+/)
    .map((w) => w[0])
    .slice(0, 2)
    .join('')
    .toUpperCase(),
)

const themes = computed(() => [
  { value: 'light' as Theme, label: t('shell.themeLightShort'), icon: 'i-lucide-sun' },
  { value: 'dark' as Theme, label: t('shell.themeDarkShort'), icon: 'i-lucide-moon' },
  { value: 'system' as Theme, label: t('shell.themeSystemShort'), icon: 'i-lucide-monitor' },
])
async function setTheme(theme: Theme) {
  colorMode.preference = theme
  try {
    await api.patch<Account>('/account', { preferences: { theme } })
  } catch {
    toast.add({ color: 'warning', title: t('shell.themeNotSaved') })
  }
}

function showHelp() {
  open.value = false
  help.value = true
}

const asking = ref(false)
const unsent = unsentChanges
async function leave(sure = false) {
  open.value = false
  asking.value = !sure && unsentChanges.value > 0
  if (asking.value) return
  await signOut()
  await navigateTo({ path: '/signin', query: { signed_out: '1' } })
}
</script>

<template>
  <UPopover v-if="session" v-bind="$attrs" v-model:open="open" :content="compact ? { side: 'bottom', align: 'end', sideOffset: 8 } : { side: 'top', align: 'start', sideOffset: 8 }" :ui="{ content: 'w-[296px] rounded-[20px] p-2 shadow-[var(--cloudy-shadow-sheet)]' }">
    <button
      v-if="compact"
      type="button"
      class="grid size-11 shrink-0 place-items-center rounded-full bg-(image:--cloudy-avatar-gradient) text-sm font-semibold text-white shadow-[0_6px_14px_var(--cloudy-shadow)]"
    >
      <!-- Named by its content (no aria-label): the initials are shown, the full name is announced. -->
      <span aria-hidden="true">{{ initials }}</span>
      <span class="sr-only">{{ `${session.user.full_name}, ${$t('nav.menu')}` }}</span>
    </button>
    <button
      v-else
      type="button"
      class="flex w-full items-center gap-2.5 rounded-xl p-2 text-start transition-colors hover:bg-(--ui-bg-elevated)"
    >
      <span class="flex size-9 shrink-0 items-center justify-center rounded-full bg-(image:--cloudy-avatar-gradient) text-[13px] font-semibold text-white" aria-hidden="true">{{ initials }}</span>
      <span class="min-w-0 flex-1">
        <span class="block truncate text-sm font-semibold text-(--ui-text-highlighted)">{{ session.user.full_name }}</span>
        <span class="block truncate text-[12.5px] text-(--ui-text-dimmed)">{{ session.admin ? $t('shell.roleAdmin') : $t('shell.roleMember') }}</span>
        <span class="sr-only">, {{ $t('nav.menu') }}</span>
      </span>
      <UIcon name="i-lucide-chevron-up" class="size-4 shrink-0 text-(--ui-text-muted)" />
    </button>

    <template #content>
      <div class="flex items-center gap-3 px-3 pb-3 pt-2">
        <span class="flex size-11 shrink-0 items-center justify-center rounded-full bg-(image:--cloudy-avatar-gradient) font-semibold text-white" aria-hidden="true">{{ initials }}</span>
        <span class="min-w-0">
          <span class="block truncate font-medium text-(--ui-text-highlighted)">{{ session.user.full_name }}</span>
          <span class="block truncate text-sm text-(--ui-text-muted)">{{ session.user.email }}</span>
        </span>
      </div>
      <p id="shell-theme" class="px-3 pb-1.5 text-[11.5px] font-semibold uppercase tracking-[0.08em] text-(--ui-text-dimmed)">{{ $t('shell.theme') }}</p>
      <div class="mx-2 flex gap-1 rounded-xl bg-(--ui-bg-elevated) p-1" role="radiogroup" aria-labelledby="shell-theme">
        <button
          v-for="th in themes"
          :key="th.value"
          type="button"
          role="radio"
          :aria-checked="colorMode.preference === th.value"
          class="flex flex-1 items-center justify-center gap-1.5 rounded-lg py-1.5 text-sm transition-colors"
          :class="colorMode.preference === th.value ? 'bg-(--ui-bg) font-medium text-(--ui-text-highlighted) shadow-sm' : 'text-(--ui-text-muted) hover:text-(--ui-text-highlighted)'"
          @click="setTheme(th.value)"
        >
          <UIcon :name="th.icon" class="size-4" />{{ th.label }}
        </button>
      </div>
      <USeparator class="my-2" />
      <nav class="flex flex-col" :aria-label="$t('nav.menu')">
        <NuxtLink to="/account" class="flex items-center gap-3 rounded-xl px-3 py-2.5 text-[15px] hover:bg-(--ui-bg-elevated)" @click="open = false">
          <UIcon name="i-lucide-settings" class="size-5 text-(--cloudy-icon)" />{{ $t('nav.account') }}
        </NuxtLink>
        <NuxtLink v-if="session.admin" to="/admin" class="flex items-center gap-3 rounded-xl px-3 py-2.5 text-[15px] hover:bg-(--ui-bg-elevated)" @click="open = false">
          <UIcon name="i-lucide-shield" class="size-5 text-(--cloudy-icon)" />{{ $t('shell.serverAdmin') }}
        </NuxtLink>
        <button type="button" class="flex items-center gap-3 rounded-xl px-3 py-2.5 text-start text-[15px] hover:bg-(--ui-bg-elevated)" @click="showHelp">
          <UIcon name="i-lucide-circle-help" class="size-5 text-(--cloudy-icon)" />{{ $t('shell.help') }}
        </button>
      </nav>
      <USeparator class="my-2" />
      <button type="button" class="flex w-full items-center gap-3 rounded-xl px-3 py-2.5 text-start text-[15px] text-(--ui-error) hover:bg-(--ui-bg-elevated)" @click="leave()">
        <UIcon name="i-lucide-log-out" class="size-5" />{{ $t('nav.signOut') }}
      </button>
    </template>
  </UPopover>
  <!-- Flow changes that never reached the server would be lost with the session (D-206). -->
  <UModal v-model:open="asking" :title="$t('flow.signOutTitle')" :description="$t('flow.signOutBody', { count: unsent }, unsent)">
    <template #footer>
      <UButton color="neutral" @click="asking = false">{{ $t('flow.staySignedIn') }}</UButton>
      <UButton color="error" variant="soft" @click="asking = false; leave(true)">{{ $t('flow.signOutAnyway') }}</UButton>
    </template>
  </UModal>
</template>
