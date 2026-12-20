<script setup lang="ts">
import type { AppId, AppStatus } from '~/utils/types'

// An app on Home (design 06-accueil): its icon, name and state. Opens the app when it is available.
const props = defineProps<{ app: AppId; allowed: boolean; status: AppStatus | null; note?: string; compact?: boolean }>()
const { t } = useI18n()
// A string `is` would render an inert <nuxtlink> element: NuxtLink is auto-imported, not global.
const NuxtLink = resolveComponent('NuxtLink')
const name = computed(() => t(`apps.${props.app}.name`))
const note = computed(() => {
  if (!props.allowed) return t('launcher.noAccess')
  if (props.status?.blocked_by === 'storage') return t('launcher.storageDown')
  if (props.status && !props.status.ready) return t('launcher.notBuilt')
  return props.note ?? t(`apps.${props.app}.description`)
})
</script>

<template>
  <component
    :is="allowed ? NuxtLink : 'div'"
    :to="allowed ? `/${app}` : undefined"
    class="flex flex-col items-center rounded-[28px] py-1.5 text-center focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-(--ui-primary)"
    :class="[allowed ? 'lift' : 'opacity-60', compact ? 'w-[64px] gap-2 sm:w-[112px] sm:gap-3' : 'w-[132px] gap-3']"
  >
    <img
      :src="`/brand/${app}.svg`"
      alt=""
      width="104"
      height="104"
      class="drop-shadow-[0_10px_22px_var(--cloudy-shadow)]"
      :class="compact ? 'size-[60px] sm:size-[84px]' : 'size-[104px]'"
    >
    <span class="flex flex-col gap-0.5">
      <span v-if="allowed" class="sr-only">{{ t('launcher.open', { app: name }) }}: </span>
      <span class="font-semibold text-(--ui-text-highlighted)" :class="compact ? 'text-[13px] sm:text-base' : 'text-base'">{{ name }}</span>
      <span class="text-[13px] text-(--ui-text-dimmed)" :class="compact ? 'hidden sm:block' : ''">{{ note }}</span>
    </span>
  </component>
</template>
