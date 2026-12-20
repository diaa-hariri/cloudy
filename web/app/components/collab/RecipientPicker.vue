<script setup lang="ts">
import type { Recipient } from '~/utils/types'

// The one recipient picker (D-193) for Drive sharing, Lens album sharing and Lens Partner Sharing. It lists
// only the accounts of this server that can use the app (`GET /{app}/recipients`: never the caller, never
// anyone outside the app, no phone contacts), searches them by name or address and selects several. The
// dialog that hosts it keeps its own roles and sends its existing share requests for the selection.
const props = defineProps<{ app: 'drive' | 'lens'; exclude?: string[]; disabled?: boolean }>()
const selected = defineModel<Recipient[]>({ default: () => [] })
const { t } = useI18n()
const api = useApi()
const uid = useId()

const query = ref('')
const rows = ref<Recipient[] | null>(null)
const more = ref(false)
const failed = ref(false)
let seq = 0
async function load(q: string) {
  const n = ++seq
  try {
    const body = await api.get<{ recipients: Recipient[]; more: boolean }>(`/${props.app}/recipients${q ? `?q=${encodeURIComponent(q)}` : ''}`)
    if (n !== seq) return
    rows.value = body.recipients
    more.value = body.more
    failed.value = false
  } catch {
    if (n === seq) failed.value = true
  }
}
onMounted(() => load(''))
let timer: ReturnType<typeof setTimeout> | undefined
watch(query, (q) => {
  clearTimeout(timer)
  timer = setTimeout(() => load(q.trim()), 180)
})
onBeforeUnmount(() => clearTimeout(timer))

const excluded = computed(() => new Set((props.exclude || []).map((e) => e.toLowerCase())))
const candidates = computed(() => (rows.value || []).filter((r) => !excluded.value.has(r.email.toLowerCase())))
const isSelected = (r: Recipient) => selected.value.some((s) => s.id === r.id)
function toggle(r: Recipient) {
  selected.value = isSelected(r) ? selected.value.filter((s) => s.id !== r.id) : [...selected.value, r]
}
const appName = computed(() => t(`apps.${props.app}.name`))
</script>

<template>
  <div class="flex flex-col gap-2" data-testid="recipient-picker">
    <div v-if="selected.length" class="flex flex-wrap gap-1.5" :aria-label="t('recipients.selected', selected.length)" role="group">
      <span v-for="s in selected" :key="s.id" class="inline-flex min-h-9 items-center gap-1.5 rounded-full bg-(--ui-bg-elevated) ps-1 pe-0.5 text-sm font-medium text-(--ui-text-highlighted) ring-1 ring-(--ui-border)">
        <CollabAvatar :person="s" size="sm" />
        <span class="max-w-40 truncate">{{ s.name || s.email }}</span>
        <button
          type="button"
          class="grid size-8 place-items-center rounded-full text-(--ui-text-muted) hover:bg-(--ui-bg-accented) hover:text-(--ui-text-highlighted)"
          :aria-label="t('recipients.remove', { name: s.name || s.email })"
          :disabled="disabled"
          @click="toggle(s)"
        >
          <UIcon name="i-lucide-x" class="size-4" />
        </button>
      </span>
    </div>
    <UInput
      v-model="query"
      icon="i-lucide-search"
      size="lg"
      type="search"
      autocomplete="off"
      :placeholder="t('recipients.search')"
      :aria-label="t('recipients.search')"
      :aria-controls="candidates.length ? `${uid}-list` : undefined"
      :disabled="disabled"
      class="w-full"
      data-testid="recipient-search"
    />
    <p v-if="failed" class="text-sm text-(--ui-error)" role="alert">{{ t('recipients.failed') }}</p>
    <div v-else-if="!rows" class="space-y-1" role="status"><USkeleton v-for="i in 3" :key="i" class="h-12" /><span class="sr-only">{{ t('common.loading') }}</span></div>
    <template v-else>
      <ul
        v-if="candidates.length"
        :id="`${uid}-list`"
        class="max-h-64 overflow-y-auto rounded-xl ring-1 ring-(--ui-border)"
        :aria-label="t('recipients.list', { app: appName })"
      >
        <li v-for="r in candidates" :key="r.id">
          <label class="flex min-h-12 cursor-pointer items-center gap-3 px-3 py-1.5 hover:bg-(--ui-bg-elevated)/70" :class="disabled && 'pointer-events-none opacity-60'">
            <input
              type="checkbox"
              class="size-5 shrink-0 accent-(--ui-primary)"
              :checked="isSelected(r)"
              :disabled="disabled"
              :data-testid="`recipient-${r.email}`"
              @change="toggle(r)"
            >
            <CollabAvatar :person="r" size="md" />
            <span class="min-w-0 flex-1">
              <span class="block truncate text-sm font-semibold text-(--ui-text-highlighted)">{{ r.name || r.email }}</span>
              <span class="block truncate text-xs text-(--ui-text-muted)" dir="ltr">{{ r.email }}</span>
            </span>
          </label>
        </li>
      </ul>
      <p v-else class="rounded-xl border border-dashed border-(--ui-border) px-4 py-4 text-center text-sm text-(--ui-text-muted)" role="status">
        {{ query.trim() ? t('recipients.noMatch', { q: query.trim() }) : rows.length ? t('recipients.allHave', { app: appName }) : t('recipients.none', { app: appName }) }}
      </p>
      <p v-if="more" class="text-xs text-(--ui-text-muted)">{{ t('recipients.more') }}</p>
    </template>
  </div>
</template>
