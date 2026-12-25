<script setup lang="ts">
import type { Account, StartApp, Theme } from '~/utils/types'

const props = defineProps<{ account: Account }>()
const emit = defineEmits<{ updated: [Account] }>()
const { t, locale, locales } = useI18n()
const api = useApi()
const toast = useToast()
const errorText = useErrorText()
const preferences = useAccountPreferences()

const languageItems = computed(() => locales.value.map((l) => ({ label: l.name ?? l.code, value: l.code as string })))
const themeItems = computed(() =>
  (['system', 'light', 'dark'] as Theme[]).map((value) => ({ label: t(`account.themes.${value}`), value })),
)
const startItems = computed(() =>
  (['launcher', 'lens', 'drive'] as StartApp[])
    .filter((value) => value === 'launcher' || props.account.apps[value])
    .map((value) => ({ label: t(`account.startApps.${value}`), value })),
)

const language = ref<string>(props.account.preferences.language?.slice(0, 2) || locale.value)
const theme = ref<Theme>(props.account.preferences.theme)
const startApp = ref<StartApp>(props.account.preferences.start_app)
const hoverVideo = ref(props.account.preferences.hover_video !== false)
// This server translates what people write (D-216); each person chooses to see it.
const translate = ref(!!props.account.preferences.translate)
const hoverLive = ref(props.account.preferences.hover_live !== false)
// This device only (plugins/motion.client.ts).
const reduceMotion = ref(false)
onMounted(() => (reduceMotion.value = localStorage.getItem('cloudy-reduce-motion') === '1'))
watch(reduceMotion, (on) => {
  localStorage.setItem('cloudy-reduce-motion', on ? '1' : '0')
  document.documentElement.classList.toggle('reduce-motion', on)
})
const hover = useHoverPreferences()

// Each change is saved at once and applied to this browser.
async function save(change: Partial<Account['preferences']>) {
  try {
    const updated = await api.patch<Account>('/account', { preferences: change })
    emit('updated', updated)
    await preferences.apply(updated.preferences)
    toast.add({ title: t('common.saved'), color: 'success', icon: 'i-lucide-circle-check' })
  } catch (e) {
    toast.add({ title: errorText(e), color: 'error', icon: 'i-lucide-circle-alert' })
  }
}

watch(language, (value) => save({ language: value }))
watch(theme, (value) => save({ theme: value }))
const { load: loadSession } = useSession()
watch(translate, async (value) => { await save({ translate: value }); await loadSession() })
watch(startApp, (value) => save({ start_app: value }))
watch([hoverVideo, hoverLive], ([video, live]) => {
  hover.set({ video, live })
  save({ hover_video: video, hover_live: live })
})
</script>

<template>
  <AccountSection :title="$t('account.tabs.preferences')">
    <div class="max-w-md space-y-6">
      <UFormField :label="$t('account.language')" name="language">
        <USelect v-model="language" :items="languageItems" icon="i-lucide-languages" class="w-full" />
      </UFormField>
      <USwitch v-if="account.translation" v-model="translate" :label="$t('account.translate.label')" :description="$t('account.translate.hint')" />
      <UFormField :label="$t('account.theme')" name="theme">
        <URadioGroup v-model="theme" :items="themeItems" variant="table" orientation="horizontal" />
      </UFormField>
      <UFormField :label="$t('account.startApp')" name="start_app">
        <USelect v-model="startApp" :items="startItems" class="w-full" />
      </UFormField>
      <fieldset v-if="account.apps.lens" class="space-y-3">
        <legend class="text-sm font-medium text-(--ui-text-highlighted)">{{ $t('account.hover.title') }}</legend>
        <USwitch v-model="hoverVideo" :label="$t('account.hover.video')" :description="$t('account.hover.videoHint')" />
        <USwitch v-model="hoverLive" :label="$t('account.hover.live')" :description="$t('account.hover.liveHint')" />
        <p class="text-xs text-(--ui-text-muted)">{{ $t('account.hover.reducedMotion') }}</p>
      </fieldset>
      <AccountLensOrganize v-if="account.apps.lens" />
      <AccountScanNaming v-if="account.apps.drive" />
      <USwitch v-model="reduceMotion" :label="$t('account.motion.label')" :description="$t('account.motion.hint')" />
    </div>
  </AccountSection>
</template>
