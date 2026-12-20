<script setup lang="ts">
import type { ScanNaming } from '~/composables/useDrive'

// Scanned document names (D-174): read on the server from the scan's text, never sent anywhere else.
const { t } = useI18n()
const drive = useDrive()
const toast = useToast()
const errorText = useErrorText()

const prefs = ref<ScanNaming | null>(null)
const busy = ref(false)
const people = ref<string[]>([])

onMounted(async () => {
  try {
    prefs.value = await drive.scanNaming()
    people.value = [...prefs.value.known_people]
  } catch (e) {
    toast.add({ title: errorText(e), color: 'error', icon: 'i-lucide-circle-alert' })
  }
})

const modes = computed(() => (['suggest', 'auto', 'off'] as const).map((value) => ({
  value,
  label: t(`account.scanNaming.modes.${value}`),
  description: t(`account.scanNaming.modes.${value}Hint`),
})))

async function save(body: Partial<ScanNaming>) {
  busy.value = true
  try {
    prefs.value = await drive.saveScanNaming(body)
    people.value = [...prefs.value.known_people]
    toast.add({ title: t('account.scanNaming.saved'), color: 'success', icon: 'i-lucide-circle-check' })
  } catch (e) {
    toast.add({ title: errorText(e), color: 'error', icon: 'i-lucide-circle-alert' })
  } finally {
    busy.value = false
  }
}
const peopleChanged = computed(() => !!prefs.value && people.value.join('\n') !== prefs.value.known_people.join('\n'))
</script>

<template>
  <fieldset class="space-y-3" aria-describedby="scan-naming-privacy">
    <legend class="text-sm font-medium text-(--ui-text-highlighted)">{{ $t('account.scanNaming.title') }}</legend>
    <URadioGroup
      :model-value="prefs?.mode"
      :items="modes"
      :disabled="!prefs || busy"
      :aria-label="$t('account.scanNaming.title')"
      @update:model-value="(mode) => save({ mode: mode as ScanNaming['mode'] })"
    />
    <div v-if="prefs && prefs.mode !== 'off'" class="space-y-2">
      <label for="scan-naming-people" class="block text-sm text-(--ui-text)">{{ $t('account.scanNaming.people') }}</label>
      <UInputTags id="scan-naming-people" v-model="people" :max-length="80" :placeholder="$t('account.scanNaming.peoplePlaceholder')" class="w-full" />
      <p class="text-xs text-(--ui-text-muted)">{{ $t('account.scanNaming.peopleHint') }}</p>
      <UButton v-if="peopleChanged" :loading="busy" variant="outline" :label="$t('common.save')" @click="save({ known_people: people })" />
    </div>
    <p id="scan-naming-privacy" class="text-xs text-(--ui-text-muted)">{{ $t('account.scanNaming.privacy') }}</p>
  </fieldset>
</template>
