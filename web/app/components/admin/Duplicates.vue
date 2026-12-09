<script setup lang="ts">
import type { AdminDuplicates } from '~/utils/types'

// Duplicate detection (Administration › Smart search): progress, pairs found by level, groups waiting
// for review, and the thresholds. Changing a threshold examines every item again; review decisions stay.
const api = useApi()
const f = useFormat()
const toast = useToast()
const errorText = useErrorText()
const { t } = useI18n()
const data = ref<AdminDuplicates | null>(null)
async function load() {
  data.value = await api.get<AdminDuplicates>('/admin/lens/duplicates').catch(() => data.value)
}
onMounted(load)
let timer: ReturnType<typeof setInterval> | undefined
onMounted(() => (timer = setInterval(() => document.visibilityState === 'visible' && load(), 10_000)))
onBeforeUnmount(() => clearInterval(timer))

const draft = reactive({ identical_pixels: 0.25, near_pixels: 0.6, copy_distance: 0.06, edit_distance: 0.1, similar_distance: 0.06, similar_seconds: 600 })
watch(() => data.value?.settings, (s) => s && Object.assign(draft, s), { immediate: true })
const saving = ref(false)
async function save(body: Partial<AdminDuplicates['settings']>) {
  saving.value = true
  try {
    data.value = await api.patch<AdminDuplicates>('/admin/lens/duplicates', body)
    toast.add({ title: t('common.saved'), color: 'success' })
  } catch (e) {
    toast.add({ title: errorText(e), color: 'error' })
  } finally {
    saving.value = false
  }
}
async function detectAgain() {
  try {
    const { queued } = await api.post<{ queued: number }>('/admin/lens/duplicates/detect', {})
    toast.add({ title: t('admin.dupes.queued', { count: queued }), color: 'success' })
    await load()
  } catch (e) {
    toast.add({ title: errorText(e), color: 'error' })
  }
}
const fieldsList = [
  { key: 'identical_pixels', step: 0.01 },
  { key: 'near_pixels', step: 0.05 },
  { key: 'copy_distance', step: 0.005 },
  { key: 'edit_distance', step: 0.005 },
  { key: 'similar_distance', step: 0.005 },
  { key: 'similar_seconds', step: 30 },
] as const
const open = (level: string) => (data.value?.groups[`${level}:open`] ?? 0) + (data.value?.groups[`${level}:skipped`] ?? 0)
const reviewed = (level: string) => (data.value?.groups[`${level}:resolved`] ?? 0) + (data.value?.groups[`${level}:dismissed`] ?? 0)
</script>

<template>
  <section class="rounded-xl bg-(--ui-bg) p-6 ring-1 ring-(--ui-border)" :aria-labelledby="'dupes-admin'">
    <div class="flex flex-wrap items-center gap-3">
      <h2 id="dupes-admin" class="me-auto flex items-center gap-2 font-semibold text-(--ui-text-highlighted)"><UIcon name="i-lucide-copy" class="size-4" />{{ $t('admin.dupes.title') }}</h2>
      <USwitch v-if="data" :model-value="data.settings.enabled" :label="$t('admin.faces.enabled')" :disabled="saving" @update:model-value="(v: boolean) => save({ enabled: v })" />
      <UButton color="neutral" variant="outline" icon="i-lucide-rotate-ccw" :disabled="!data" @click="detectAgain">{{ $t('admin.dupes.detectAgain') }}</UButton>
    </div>
    <p class="mt-1 max-w-3xl text-sm text-(--ui-text-muted)">{{ $t('admin.dupes.intro') }}</p>
    <USkeleton v-if="!data" class="mt-4 h-24" />
    <template v-else>
      <dl class="mt-4 grid grid-cols-2 gap-3 text-sm md:grid-cols-4">
        <div class="rounded-lg bg-(--ui-bg-elevated)/60 p-3"><dt class="text-xs text-(--ui-text-muted)">{{ $t('admin.dupes.examined') }}</dt><dd class="font-medium tabular-nums">{{ f.number(data.examined) }}<span v-if="data.pending" class="text-(--ui-text-muted)"> · {{ $t('admin.dupes.pending', { count: data.pending }) }}</span></dd></div>
        <div class="rounded-lg bg-(--ui-bg-elevated)/60 p-3"><dt class="text-xs text-(--ui-text-muted)">{{ $t('admin.dupes.pairs') }}</dt><dd class="font-medium tabular-nums">{{ ['exact', 'identical', 'near', 'similar'].map((l) => `${$t(`lens.dupes.match.${l}`)} ${f.number(data!.pairs[l] ?? 0)}`).join(' · ') }}</dd></div>
        <div class="rounded-lg bg-(--ui-bg-elevated)/60 p-3"><dt class="text-xs text-(--ui-text-muted)">{{ $t('admin.dupes.duplicateGroups') }}</dt><dd class="font-medium tabular-nums">{{ $t('admin.dupes.groupState', { open: open('duplicate'), reviewed: reviewed('duplicate') }) }}</dd></div>
        <div class="rounded-lg bg-(--ui-bg-elevated)/60 p-3"><dt class="text-xs text-(--ui-text-muted)">{{ $t('admin.dupes.similarGroups') }}</dt><dd class="font-medium tabular-nums">{{ $t('admin.dupes.groupState', { open: open('similar'), reviewed: reviewed('similar') }) }}</dd></div>
      </dl>
      <form class="mt-5 grid gap-4 sm:grid-cols-2 xl:grid-cols-3" @submit.prevent="save({ ...draft })">
        <UFormField v-for="fl in fieldsList" :key="fl.key" :label="$t(`admin.dupes.field.${fl.key}`)" :help="$t(`admin.dupes.help.${fl.key}`)">
          <UInputNumber v-model="draft[fl.key]" :step="fl.step" :min="0" :format-options="{ maximumFractionDigits: 3 }" class="w-full" />
        </UFormField>
        <div class="flex items-end sm:col-span-2 xl:col-span-3">
          <UButton type="submit" :loading="saving">{{ $t('common.save') }}</UButton>
        </div>
      </form>
    </template>
  </section>
</template>
