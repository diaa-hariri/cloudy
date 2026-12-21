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
  separation: boolean
  /** Manual duplex with the QR control sheet (D-202), and the second pass's calibrated order, turn and wait. */
  duplex: boolean
  duplex_order: 'reversed' | 'same'
  duplex_rotation: 0 | 180
  duplex_wait: number
}

const model = defineModel<ScannerSettingsModel>({ required: true })
const props = defineProps<{ resolutions?: number[]; colorModes?: string[] }>()
const { t, locale } = useI18n()
// The separator sheet (D-200): one static A4 PDF per language, the same codes in all of them.
const sheetUrl = computed(() => `/separator/cloudy-separator-${['fr', 'ar'].includes(locale.value) ? locale.value : 'en'}.pdf`)
const api = useApi()
const orderItems = computed(() => (['reversed', 'same'] as const).map((v) => ({ label: t(`admin.scanners.duplex.order.${v}`), value: v })))
const rotationItems = computed(() => ([0, 180] as const).map((v) => ({ label: t(`admin.scanners.duplex.rotation.${v}`), value: v })))
const waitItems = computed(() => [60, 120, 180, 300, 600].map((v) => ({ label: t('admin.scanners.duplex.seconds', { n: v }), value: v })))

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
    <div>
      <USwitch v-model="model.separation" :label="$t('admin.scanners.separation')" :description="$t('admin.scanners.separationHelp')" data-testid="scanner-separation" />
      <a
        :href="sheetUrl"
        target="_blank"
        rel="noopener"
        class="ms-11 mt-1.5 inline-flex items-center gap-1.5 rounded-sm text-sm font-medium text-(--ui-primary) hover:underline focus-visible:outline-2 focus-visible:outline-(--ui-primary)"
        data-testid="separator-sheet"
      >
        <UIcon name="i-lucide-download" class="size-4 shrink-0" />
        {{ $t('admin.scanners.separatorSheet') }}
      </a>
      <p class="ms-11 mt-1 text-xs text-(--ui-text-muted)" data-testid="separator-print">{{ $t('admin.scanners.separatorPrint') }}</p>
    </div>
    <div>
      <USwitch v-model="model.duplex" :label="$t('admin.scanners.duplex.label')" :description="$t('admin.scanners.duplex.help')" data-testid="scanner-duplex" />
      <div class="ms-11 mt-1.5 flex flex-wrap gap-x-5 gap-y-1">
        <a
          href="/duplex/cloudy-duplex-sheet.pdf"
          target="_blank"
          rel="noopener"
          class="inline-flex items-center gap-1.5 rounded-sm text-sm font-medium text-(--ui-primary) hover:underline focus-visible:outline-2 focus-visible:outline-(--ui-primary)"
          data-testid="duplex-sheet"
        >
          <UIcon name="i-lucide-download" class="size-4 shrink-0" />
          {{ $t('admin.scanners.duplex.sheet') }}
        </a>
        <a
          href="/duplex/cloudy-duplex-calibration.pdf"
          target="_blank"
          rel="noopener"
          class="inline-flex items-center gap-1.5 rounded-sm text-sm font-medium text-(--ui-primary) hover:underline focus-visible:outline-2 focus-visible:outline-(--ui-primary)"
          data-testid="duplex-calibration"
        >
          <UIcon name="i-lucide-download" class="size-4 shrink-0" />
          {{ $t('admin.scanners.duplex.calibrationSheet') }}
        </a>
      </div>
      <ol class="ms-11 mt-2 list-decimal space-y-0.5 ps-4 text-xs text-(--ui-text-muted)" data-testid="duplex-steps">
        <li>{{ $t('admin.scanners.duplex.step1') }}</li>
        <li>{{ $t('admin.scanners.duplex.step2') }}</li>
        <li>{{ $t('admin.scanners.duplex.step3') }}</li>
      </ol>
      <div v-if="model.duplex" class="ms-11 mt-3 grid gap-3 sm:grid-cols-3">
        <UFormField :label="$t('admin.scanners.duplex.orderLabel')" :help="$t('admin.scanners.duplex.orderHelp')">
          <USelect v-model="model.duplex_order" :items="orderItems" class="w-full" data-testid="duplex-order" />
        </UFormField>
        <UFormField :label="$t('admin.scanners.duplex.rotationLabel')">
          <USelect v-model="model.duplex_rotation" :items="rotationItems" class="w-full" />
        </UFormField>
        <UFormField :label="$t('admin.scanners.duplex.waitLabel')">
          <USelect v-model="model.duplex_wait" :items="waitItems" class="w-full" />
        </UFormField>
      </div>
    </div>
  </div>
</template>
