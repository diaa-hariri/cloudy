<script setup lang="ts">
import type { AdminUser } from '~/utils/types'

// A scanner's destination and quality: shared by setup and editing.
export interface ScannerSettingsModel {
  label: string
  account: string
  folder: string
  resolution: number
  color_mode: 'RGB24' | 'Grayscale8'
  languages: string[]
  naming: boolean
}

const model = defineModel<ScannerSettingsModel>({ required: true })
const props = defineProps<{ resolutions?: number[]; colorModes?: string[] }>()
const { t } = useI18n()
const api = useApi()

const LANGUAGES = ['fra', 'eng', 'deu', 'ara', 'ita', 'spa'] as const
const RESOLUTIONS = [150, 200, 300, 600]

// Eligible owners: enabled accounts with Drive, administrators included, accounts due for deletion left out.
// The server checks the choice again when the scanner is saved.
const accounts = ref<AdminUser[] | null>(null)
const accountsFailed = ref(false)
async function loadAccounts() {
  accountsFailed.value = false
  accounts.value = null
  try {
    const { users } = await api.get<{ users: AdminUser[] }>('/admin/users?enabled=true&limit=200')
    accounts.value = users.filter((u) => u.enabled && u.apps.drive && !u.deletion_due_at)
  } catch {
    accountsFailed.value = true
  }
}
onMounted(loadAccounts)
const accountItems = computed(() => {
  const items = (accounts.value || []).map((u) => ({ label: u.full_name || u.email, description: u.email, value: u.email }))
  // Editing: the current owner stays visible even when it is no longer listed (the server then refuses it).
  if (model.value.account && !items.some((i) => i.value === model.value.account)) {
    items.unshift({ label: model.value.account, description: model.value.account, value: model.value.account })
  }
  return items
})
const accountsEmpty = computed(() => !!accounts.value && !accounts.value.length)
const resolutionItems = computed(() =>
  RESOLUTIONS.filter((r) => !props.resolutions?.length || props.resolutions.includes(r)).map((r) => ({
    label: t(`admin.scanners.dpi.${r}`),
    value: r,
  })),
)
const colorItems = computed(() =>
  (['Grayscale8', 'RGB24'] as const)
    .filter((c) => !props.colorModes?.length || props.colorModes.includes(c))
    .map((c) => ({ label: t(`admin.scanners.color.${c}`), value: c })),
)
function toggleLanguage(code: string, on: boolean | 'indeterminate') {
  const set = new Set(model.value.languages)
  if (on === true) set.add(code)
  else set.delete(code)
  model.value.languages = LANGUAGES.filter((l) => set.has(l))
}
</script>

<template>
  <div class="space-y-4">
    <UFormField :label="$t('admin.scanners.label')" required>
      <UInput v-model="model.label" class="w-full" maxlength="80" />
    </UFormField>
    <div class="grid gap-4 sm:grid-cols-2">
      <UFormField
        :label="$t('admin.scanners.account')"
        :help="accountsFailed || accountsEmpty ? undefined : $t('admin.scanners.accountHelp')"
        :error="accountsFailed ? $t('admin.scanners.accountsFailed') : accountsEmpty ? $t('admin.scanners.accountsNone') : undefined"
        required
      >
        <USelectMenu
          v-model="model.account"
          :items="accountItems"
          value-key="value"
          :filter-fields="['label', 'description']"
          :search-input="{ placeholder: $t('admin.scanners.accountSearch'), icon: 'i-lucide-search' }"
          :loading="!accounts && !accountsFailed"
          :disabled="accountsFailed"
          class="w-full"
          :ui="{ placeholder: 'text-(--ui-text-muted)' }"
          :placeholder="!accounts && !accountsFailed ? $t('common.loading') : $t('admin.scanners.chooseAccount')"
          data-testid="scanner-account"
        >
          <template #item-description="{ item }">
            <span dir="ltr">{{ item.description }}</span>
          </template>
          <template #empty="{ searchTerm }">
            {{ searchTerm ? $t('admin.scanners.accountNoMatch', { q: searchTerm }) : $t('admin.scanners.accountsNone') }}
          </template>
        </USelectMenu>
        <UButton v-if="accountsFailed" class="mt-2" size="sm" variant="soft" icon="i-lucide-rotate-cw" @click="loadAccounts">
          {{ $t('admin.scanners.accountsRetry') }}
        </UButton>
      </UFormField>
      <UFormField :label="$t('admin.scanners.folder')" :help="$t('admin.scanners.folderHelp')" required>
        <UInput v-model="model.folder" class="w-full" maxlength="255" icon="i-lucide-folder" />
      </UFormField>
    </div>
    <div class="grid gap-4 sm:grid-cols-2">
      <UFormField :label="$t('admin.scanners.resolution')">
        <USelect v-model="model.resolution" :items="resolutionItems" class="w-full" />
      </UFormField>
      <UFormField :label="$t('admin.scanners.colorMode')">
        <USelect v-model="model.color_mode" :items="colorItems" class="w-full" />
      </UFormField>
    </div>
    <fieldset>
      <legend class="mb-1 text-sm font-medium text-(--ui-text-highlighted)">{{ $t('admin.scanners.languages') }}</legend>
      <p class="mb-2 text-xs text-(--ui-text-muted)">{{ $t('admin.scanners.languagesHelp') }}</p>
      <div class="flex flex-wrap gap-x-5 gap-y-2">
        <UCheckbox
          v-for="code in LANGUAGES"
          :key="code"
          :model-value="model.languages.includes(code)"
          :label="$t(`admin.scanners.lang.${code}`)"
          @update:model-value="toggleLanguage(code, $event)"
        />
      </div>
    </fieldset>
    <USwitch v-model="model.naming" :label="$t('admin.scanners.naming')" :description="$t('admin.scanners.namingHelp')" />
  </div>
</template>
