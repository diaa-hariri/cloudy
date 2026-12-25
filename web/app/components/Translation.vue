<script setup lang="ts">
import type { Wording } from '~/composables/useWords'
import type { TextTranslation, Translatable } from '~/utils/types'

// Beside a text shown in the reader's language: where it comes from, the original, and for those who can change the
// record their own wording or another try (D-216). Nothing at all when the text is shown as it was written. Under a
// field (`edit`), the original can also be put in it, and rewriting a translation says what that does.
const props = defineProps<{ app: 'flow' | 'basket' | 'agenda' | 'tempo'; kind: string; row: Translatable & { id: string }; field: string; canEdit?: boolean; edit?: Wording; icon?: boolean }>()
const { t } = useI18n()
const api = useApi()
const toast = useToast()
const errorText = useErrorText()
const { lang, isTranslated, translation, language } = useWords()

const now = computed(() => translation(props.row, props.field))
const original = computed(() => ((props.row as unknown as Record<string, string | null>)[props.field] ?? ''))
const shown = computed(() => isTranslated(props.row, props.field))
// The original is in another language, but no reliable translation into this one: one can still be written by hand.
const missing = computed(() => !!props.canEdit && now.value?.state === 'done' && now.value.lang !== lang.value && !now.value.text[lang.value])
const failed = computed(() => !!props.canEdit && now.value?.state === 'failed')
const visible = computed(() => shown.value || (!props.icon && (missing.value || failed.value)))
const from = computed(() => language(now.value?.lang ?? null))
const label = computed(() => {
  if (failed.value) return t('translation.failed')
  if (missing.value) return t('translation.missing')
  if (props.edit?.source) return from.value ? t('translation.originalIn', { language: from.value }) : t('translation.original')
  return from.value ? t('translation.from', { language: from.value }) : t('translation.translated')
})
const byHand = computed(() => !!now.value?.manual?.includes(lang.value))

const open = ref(false)
const wording = ref('')
const busy = ref(false)
watch(open, (v) => v && (wording.value = now.value?.text[lang.value] ?? ''))
const base = computed(() => `/translation/${props.app}/${props.kind}/${props.row.id}`)
async function run(call: () => Promise<TextTranslation>, done: string) {
  busy.value = true
  try {
    await call() // the record itself comes again with the app's change event
    open.value = false
    toast.add({ title: done, icon: 'i-lucide-languages' })
  } catch (e) {
    toast.add({ title: errorText(e, { not_found: t('translation.changed'), not_translated: t('translation.changed') }), color: 'error' })
  } finally {
    busy.value = false
  }
}
const save = () => run(() => api.put(base.value, { field: props.field, lang: lang.value, text: wording.value.trim() }), t('common.saved'))
function swap() {
  props.edit!.fill(!props.edit!.source)
  open.value = false
}
const again = () => run(() => api.post(`${base.value}/again`, { field: props.field }), t('translation.again'))
</script>

<template>
  <div v-if="visible || edit?.replaces">
  <UPopover v-if="visible" v-model:open="open" :content="{ align: 'start', collisionPadding: 12 }" :ui="{ content: 'w-[min(22rem,calc(100vw-24px))]' }">
    <button
      type="button"
      class="inline-flex max-w-full items-center gap-1.5 rounded-lg text-start text-[13px] text-(--ui-text-muted) hover:text-(--ui-text) pointer-coarse:min-h-11"
      :class="icon ? 'size-9 shrink-0 justify-center pointer-coarse:size-11' : 'min-h-7'"
      :aria-label="icon ? label : undefined"
      data-testid="translation"
    ><UIcon name="i-lucide-languages" class="size-4 shrink-0" /><bdi v-if="!icon" class="truncate">{{ label }}</bdi></button>
    <template #content>
      <div class="flex max-h-[min(70dvh,32rem)] flex-col gap-4 overflow-y-auto p-4">
        <div>
          <p class="mb-1 text-[13px] font-semibold text-(--ui-text-muted)">{{ from ? $t('translation.originalIn', { language: from }) : $t('translation.original') }}</p>
          <p class="whitespace-pre-wrap text-[15px] text-(--ui-text-highlighted) [overflow-wrap:anywhere]" dir="auto" data-testid="translation-original">{{ original }}</p>
          <UButton v-if="edit && shown && !edit.touched" class="mt-2" size="sm" color="neutral" variant="outline" :icon="edit.source ? 'i-lucide-languages' : 'i-lucide-pencil'" data-testid="translation-swap" @click="swap">{{ edit.source ? $t('translation.showTranslation') : $t('translation.editOriginal') }}</UButton>
        </div>
        <p v-if="failed || missing" class="text-[14px] text-(--ui-text-muted)">{{ failed ? $t('translation.failedHelp') : $t('translation.missingHelp') }}</p>
        <form v-if="canEdit" class="flex flex-col gap-2" @submit.prevent="save">
          <UFormField v-if="!failed" :label="$t('translation.inLanguage', { language: language(lang) })" :hint="byHand ? $t('translation.byHand') : undefined">
            <UTextarea v-model="wording" :rows="1" autoresize :maxrows="6" class="w-full" dir="auto" />
          </UFormField>
          <div class="flex flex-wrap gap-2">
            <UButton v-if="!failed" type="submit" size="sm" color="neutral" :loading="busy" :disabled="!wording.trim() || wording.trim() === (now?.text[lang] ?? '')">{{ $t('common.save') }}</UButton>
            <UButton size="sm" color="neutral" variant="ghost" icon="i-lucide-rotate-cw" :disabled="busy" @click="again">{{ $t('translation.tryAgain') }}</UButton>
          </div>
        </form>
      </div>
    </template>
  </UPopover>
  <p v-if="edit?.replaces" class="mt-1 text-[13px] text-(--ui-text-muted)" role="status" data-testid="translation-replaces">{{ $t('translation.replaces') }}</p>
  </div>
</template>
