<script setup lang="ts">
import type { FlowSprint, FlowTask, Person } from '~/utils/types'

// Preparing a sprint (design "Flow"): whose it is, a name if wanted, a length, and the tasks that person does. It is
// kept as a draft or started. `carry`: unfinished tasks of a sprint that ended, chosen already.
const props = defineProps<{ draft: FlowSprint | null; person: Person | null; carry: string[] }>()
const emit = defineEmits<{ close: [] }>()
const { t } = useI18n()
const flow = useFlow()
const text = useFlowText()
const toast = useToast()
const { today } = flow
onMounted(flow.loadPeople)
type Length = 'week' | 'twoWeeks' | 'month' | 'custom'
const MAX = 91
const start = computed(() => today.value)
function monthAfter(d: string) {
  const [y, m, day] = d.split('-').map(Number)
  const last = new Date(y!, m! + 1, 0).getDate()
  return addDays(isoDay(new Date(y!, m!, Math.min(day!, last))), -1)
}
const endOf = (l: Length) => (l === 'week' ? addDays(start.value, 6) : l === 'month' ? monthAfter(start.value) : addDays(start.value, 13))
const existing = props.draft
const person = ref<Person | null>(existing?.person ?? props.person)
const people = computed(() => (flow.planForOthers.value && !existing ? flow.others.value : []))
const days = existing ? daysBetween(existing.starts_on, existing.ends_on) : 13
const length = ref<Length>(days === 6 ? 'week' : days === 13 ? 'twoWeeks' : addDays(start.value, days) === endOf('month') ? 'month' : 'custom')
const custom = ref(addDays(start.value, days))
const end = computed(() => (length.value === 'custom' ? custom.value : endOf(length.value)))
watch(length, (now, before) => now === 'custom' && (custom.value = endOf(before)))
const name = ref('')
const wording = useWording(() => existing, 'name', name)
wording.fill()
const candidates = computed(() => flow.tasks.value.filter((x) => !x.done_at && doneBy(x, person.value)).sort(byDate))
// Already in another open sprint: shown, with the sprint it is in.
const blocked = (x: FlowTask) => {
  if (x.in_other_sprint) return t('flow.inOtherSprint')
  const s = x.sprint && x.sprint !== existing?.id ? flow.openSprints.value.find((y) => y.id === x.sprint) : null
  return s ? t('flow.inSprint', { sprint: text.sprint(s) }) : null
}
const before = flow.tasks.value.filter((x) => existing && x.sprint === existing.id && !x.done_at).map((x) => x.id)
const picked = ref<string[]>([...new Set([...before, ...props.carry.filter((id) => candidates.value.some((x) => x.id === id && !blocked(x)))])])
watch(person, () => (picked.value = picked.value.filter((id) => candidates.value.some((x) => x.id === id))))
const valid = computed(() => !!end.value && end.value >= start.value && daysBetween(start.value, end.value) <= MAX)

const busy = ref(false)
let made: string | null = null // a second try continues with the sprint the first one made
async function save(go: boolean) {
  if (!valid.value || busy.value) return
  busy.value = true
  await flow.retry()
  const body = { name: wording.written().replace(/\s+/g, ' ').trim() || null, starts_on: start.value, ends_on: end.value, time_zone: deviceZone() }
  const s = existing ? await flow.sprint.update(existing.id, body) : await flow.sprint.create({ id: made ?? (made = newId()), person: person.value?.id ?? null, ...body })
  let ok = !!s
  if (s) {
    const add = picked.value.filter((id) => !before.includes(id))
    const remove = before.filter((id) => !picked.value.includes(id))
    if (add.length || remove.length) ok = !!(await flow.sprint.setTasks(s.id, add, remove))
    if (ok && go) ok = !!(await flow.sprint.start(s.id, end.value))
  }
  busy.value = false
  if (!ok) return
  toast.add({ title: go ? t('flow.sprint.started', { n: s!.number }) : t('flow.sprint.saved', { n: s!.number }), icon: 'i-lucide-circle-check', duration: 5000 })
  emit('close')
}
const discarding = ref(false)
async function discard() {
  discarding.value = false
  if (await flow.sprint.remove(existing!.id)) emit('close')
}
</script>

<template>
  <div class="flex max-w-3xl flex-col gap-6">
    <section class="flex flex-col gap-5 rounded-[22px] border border-(--ui-border) bg-(--ui-bg) p-5">
      <fieldset v-if="people.length">
        <legend class="mb-2 text-sm font-medium text-(--ui-text)">{{ $t('flow.sprint.for') }}</legend>
        <div class="flex flex-wrap gap-2">
          <button v-for="p in [null, ...people]" :key="p?.id ?? 'me'" type="button" class="flex h-11 items-center gap-2 rounded-full border px-3.5 text-[15px]" :class="person?.id === p?.id ? 'border-(--app-accent) bg-(--app-tint) text-(--app-on-tint)' : 'border-(--ui-border) text-(--ui-text)'" :aria-pressed="person?.id === p?.id" @click="person = p"><CollabAvatar v-if="p" :person="p" size="xs" aria-hidden="true" /><bdi>{{ p ? shortName(p, people) : $t('flow.me') }}</bdi></button>
        </div>
      </fieldset>
      <p v-else-if="person" class="flex items-center gap-2 text-[15px] font-medium text-(--ui-text)"><CollabAvatar :person="person" size="xs" aria-hidden="true" /><bdi>{{ $t('flow.sprint.forPerson', { name: person.name }) }}</bdi></p>
      <UFormField :label="$t('flow.sprint.name')" :hint="$t('common.optional')">
        <UInput v-model="name" size="lg" class="w-full" maxlength="140" :placeholder="$t('flow.sprint.namePlaceholder')" :dir="name ? 'auto' : undefined" />
        <Translation v-if="existing" app="flow" kind="sprint" :row="existing" field="name" can-edit :edit="wording" class="mt-1" />
      </UFormField>
      <fieldset>
        <legend class="mb-2 text-sm font-medium text-(--ui-text)">{{ $t('flow.sprint.length') }}</legend>
        <div class="grid grid-cols-2 gap-1 rounded-2xl bg-(--ui-bg-elevated) p-1 sm:grid-cols-4">
          <label v-for="l in (['week', 'twoWeeks', 'month', 'custom'] as const)" :key="l" class="flex min-h-11 cursor-pointer items-center justify-center rounded-xl px-2 text-center text-[14.5px] font-medium has-focus-visible:outline-2" :class="length === l ? 'bg-(--ui-bg) text-(--ui-text-highlighted) shadow-sm' : 'text-(--ui-text-muted)'"><input v-model="length" type="radio" name="flow-length" class="sr-only" :value="l">{{ $t(`flow.sprint.lengths.${l}`) }}</label>
        </div>
      </fieldset>
      <UFormField v-if="length === 'custom'" :label="$t('flow.sprint.lastDayLabel')"><UInput v-model="custom" type="date" :min="start" :max="addDays(start, MAX)" /></UFormField>
      <p class="text-[14.5px] text-(--ui-text)">{{ valid ? $t('flow.sprint.period', { from: text.within(start), to: text.within(end) }) : $t('flow.sprint.badPeriod') }}</p>
    </section>
    <section class="rounded-[22px] border border-(--ui-border) bg-(--ui-bg) p-5" aria-labelledby="flow-pick">
      <h2 id="flow-pick" class="mb-4 font-title text-lg font-semibold text-(--ui-text-highlighted)">{{ $t('flow.sprint.pick') }}</h2>
      <FlowPickTasks v-model="picked" :tasks="candidates" :blocked="blocked" :empty="person ? $t('flow.sprint.nothingGiven', { name: person.name.split(' ')[0] }) : undefined" />
    </section>
    <div class="sticky bottom-0 z-20 -mx-1 flex flex-col gap-3 border-t border-(--ui-border) bg-(--cloudy-canvas) px-1 py-4 max-sm:bottom-[calc(68px+env(safe-area-inset-bottom))]">
      <p class="text-[14px] text-(--ui-text-muted)"><strong class="font-semibold text-(--ui-text)">{{ $t('flow.picked', { count: picked.length }, picked.length) }}</strong></p>
      <div class="flex flex-wrap gap-2">
        <UButton size="lg" color="neutral" :loading="busy" :disabled="!valid || !picked.length" @click="save(true)">{{ $t('flow.sprint.start') }}</UButton>
        <UButton size="lg" color="neutral" variant="outline" :loading="busy" :disabled="!valid" @click="save(false)">{{ $t('flow.sprint.keepDraft') }}</UButton>
        <UButton size="lg" color="neutral" variant="ghost" @click="emit('close')">{{ $t('common.cancel') }}</UButton>
        <UButton v-if="existing" size="lg" color="error" variant="ghost" class="ms-auto" icon="i-lucide-trash-2" :aria-label="$t('flow.sprint.discard')" @click="discarding = true" />
      </div>
    </div>
    <UModal v-model:open="discarding" :title="$t('flow.sprint.discard')" :description="$t('flow.sprint.discardBody')">
      <template #footer>
        <UButton color="error" @click="discard">{{ $t('flow.sprint.discard') }}</UButton>
        <UButton color="neutral" variant="ghost" @click="discarding = false">{{ $t('common.cancel') }}</UButton>
      </template>
    </UModal>
  </div>
</template>
