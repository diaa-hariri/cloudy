<script setup lang="ts">
import type { FlowTask } from '~/utils/types'

// Completed tasks (searched on the server, page by page) and tasks deleted in the last 30 days.
const props = defineProps<{ state: 'done' | 'deleted' }>()
const emit = defineEmits<{ open: [FlowTask]; toggle: [FlowTask]; day: [FlowTask] }>()
const { t } = useI18n()
const { say } = useWords()
const api = useApi()
const toast = useToast()
const errorText = useErrorText()
const flow = useFlow()
const text = useFlowText()
const rows = ref<FlowTask[] | null>(null)
const next = ref<string | null>(null)
const words = ref('')
const busy = ref(false)
let turn = 0
async function load(more = false) {
  const mine = ++turn
  busy.value = true
  try {
    const res = await api.post<{ tasks: FlowTask[]; next: string | null }>('/flow/tasks/search', { state: props.state, limit: 50, ...(words.value.trim() ? { text: words.value.trim() } : {}), ...(more && next.value ? { after: next.value } : {}) })
    if (mine !== turn) return
    rows.value = more ? [...(rows.value ?? []), ...res.tasks] : res.tasks
    next.value = res.next
  } catch (e) {
    if (mine !== turn) return
    rows.value ??= []
    toast.add({ title: errorText(e), color: 'error' })
  } finally {
    if (mine === turn) busy.value = false
  }
}
watch(() => props.state, () => { rows.value = null; words.value = ''; load() }, { immediate: true })
let typing: ReturnType<typeof setTimeout> | undefined
watch(words, () => { clearTimeout(typing); typing = setTimeout(() => load(), 250) })
onBeforeUnmount(() => clearTimeout(typing))
const groups = computed(() => {
  const out = new Map<string, FlowTask[]>()
  for (const r of rows.value ?? []) {
    if (props.state === 'done' && flow.rests(r)) continue // its project was archived meanwhile
    const day = isoDay(new Date(props.state === 'done' ? r.done_at! : r.updated_at))
    out.set(day, [...(out.get(day) ?? []), r])
  }
  return [...out.entries()]
})
function act(row: FlowTask) {
  rows.value = rows.value!.filter((r) => r.id !== row.id)
  if (props.state === 'done') {
    emit('toggle', row)
    return
  }
  flow.setDeleted(row.id, false)
  toast.add({ title: t('flow.restored'), icon: 'i-lucide-rotate-ccw', duration: 5000 })
}
</script>

<template>
  <div class="flex flex-col gap-5">
    <UInput v-if="state === 'done'" v-model="words" icon="i-lucide-search" size="lg" class="w-full max-w-md" :placeholder="$t('flow.searchDone')" :aria-label="$t('flow.searchDone')" />
    <div v-if="!rows" class="flex flex-col gap-2" role="status" :aria-label="$t('common.loading')"><div v-for="n in 4" :key="n" class="sk h-14 rounded-2xl bg-(--ui-bg-elevated)" /></div>
    <div v-else-if="!rows.length" class="flex flex-col items-center gap-3 py-12 text-center">
      <UIcon :name="state === 'done' ? 'i-lucide-circle-check' : 'i-lucide-trash-2'" class="size-10 text-(--ui-text-dimmed)" />
      <h2 class="font-title text-xl font-semibold text-(--ui-text-highlighted)">{{ words ? $t('flow.nothingFound') : state === 'done' ? $t('flow.doneEmpty') : $t('flow.deletedEmpty') }}</h2>
    </div>
    <section v-for="[day, list] in groups" :key="day" :aria-labelledby="`flow-p-${day}`">
      <h2 :id="`flow-p-${day}`" class="mb-2 px-1 text-[13px] font-semibold text-(--ui-text-muted)">{{ text.day(day) }}</h2>
      <FlowList v-if="state === 'done'" :tasks="list" :label="text.day(day)" @toggle="act" @open="(x) => emit('open', x)" @day="(x) => emit('day', x)" />
      <ul v-else class="rounded-[22px] border border-(--ui-border) bg-(--ui-bg) p-1.5" :aria-label="text.day(day)">
        <li v-for="r in list" :key="r.id" class="flex min-h-14 items-center gap-3 px-3">
          <span class="min-w-0 flex-1 text-[15.5px] text-(--ui-text) [overflow-wrap:anywhere]"><bdi>{{ say(r, 'title') }}</bdi></span>
          <UButton color="neutral" variant="outline" size="sm" icon="i-lucide-rotate-ccw" :aria-label="$t('flow.restoreOf', { title: say(r, 'title') })" @click="act(r)">{{ $t('flow.restore') }}</UButton>
        </li>
      </ul>
    </section>
    <UButton v-if="next" class="self-center" color="neutral" variant="outline" :loading="busy" @click="load(true)">{{ $t('flow.more') }}</UButton>
  </div>
</template>
