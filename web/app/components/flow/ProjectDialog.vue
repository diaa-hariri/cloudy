<script setup lang="ts">
import type { FlowColor, FlowProject, Person } from '~/utils/types'

const props = defineProps<{ project?: FlowProject | null }>()
const emit = defineEmits<{ saved: [FlowProject] }>()
const open = defineModel<boolean>('open', { default: false })
const flow = useFlow()
const name = ref('')
const wording = useWording(() => props.project, 'name', name)
const color = ref<FlowColor>('orange')
const members = shallowRef<Person[]>([])
// Who can be chosen: everybody but the owner, who is always in it; and members who could no longer be added.
const choices = computed(() => {
  const owner = props.project?.owner?.id ?? flow.people.value.find((p) => p.me)?.id
  const known = flow.people.value
  return [...known, ...members.value.filter((m) => !known.some((p) => p.id === m.id))].filter((p) => p.id !== owner)
})
const isIn = (p: Person) => members.value.some((x) => x.id === p.id)
const put = (p: Person) => { members.value = isIn(p) ? members.value.filter((x) => x.id !== p.id) : [...members.value, p] }
watch(open, (v) => {
  if (!v) return
  flow.loadPeople()
  wording.fill()
  members.value = props.project?.members.filter((p) => (props.project!.owner ? p.id !== props.project!.owner.id : !p.me)) ?? []
  // The least used colour first.
  const used = (c: FlowColor) => flow.projects.value.filter((p) => p.color === c).length
  color.value = props.project?.color ?? [...FLOW_COLORS].sort((a, b) => used(a) - used(b))[0]!
})
/** As the server lists them: the owner first, and nobody when it is not shared. */
function withOwner() {
  const owner = props.project?.owner ?? flow.people.value.find((p) => p.me)
  return members.value.length && owner ? [owner, ...members.value] : [...members.value]
}
function save() {
  const clean = name.value.replace(/\s+/g, ' ').trim()
  if (!clean) return
  const renamed = wording.touched
  open.value = false
  if (!props.project) return emit('saved', flow.addProject(clean, color.value, withOwner()))
  const before = props.project.members.map((p) => p.id).sort().join()
  const after = withOwner()
  flow.patchProject(props.project.id, { ...(renamed ? { name: clean } : {}), color: color.value, ...(before === after.map((p) => p.id).sort().join() ? {} : { members: after }) })
}
</script>

<template>
  <UModal v-model:open="open" :title="project ? $t('flow.editProject') : $t('flow.newProject')">
    <template #body>
      <form id="flow-project" class="flex flex-col gap-5" data-app="flow" @submit.prevent="save">
        <div class="flex items-center gap-3">
          <FlowInitial :name="name || '?'" :color="color" size="lg" />
          <UInput v-model="name" size="xl" class="flex-1" maxlength="140" autofocus :placeholder="$t('flow.projectName')" :aria-label="$t('flow.projectName')" :dir="name ? 'auto' : undefined" />
        </div>
        <Translation v-if="project" app="flow" kind="project" :row="project" field="name" :can-edit="project.manage" :edit="wording" class="-mt-3" />
        <div role="radiogroup" :aria-label="$t('flow.color')" class="flex flex-wrap gap-2">
          <label v-for="c in FLOW_COLORS" :key="c" class="relative flex size-11 cursor-pointer items-center justify-center rounded-full has-focus-visible:outline-2 has-focus-visible:outline-offset-2">
            <input v-model="color" type="radio" name="flow-color" :value="c" class="sr-only" :aria-label="$t(`flow.colors.${c}`)">
            <span class="flex size-8 items-center justify-center rounded-full" :class="['flow-initial', c, color === c ? 'ring-2 ring-(--ui-text-highlighted) ring-offset-2 ring-offset-(--ui-bg)' : '']"><UIcon v-if="color === c" name="i-lucide-check" class="size-4" /></span>
          </label>
        </div>
        <div v-if="choices.length" role="group" aria-labelledby="flow-members" aria-describedby="flow-members-hint">
          <h3 id="flow-members" class="mb-2 text-[13px] font-semibold text-(--ui-text-muted)">{{ $t('flow.members') }}</h3>
          <div class="flex flex-wrap gap-1.5">
            <button v-for="p in choices" :key="p.id" type="button" class="flow-pill ps-1.5!" :class="isIn(p) ? 'bg-(--ui-primary) text-(--ui-text-inverted)' : 'bg-(--ui-bg-elevated) text-(--ui-text) hover:bg-(--ui-bg-accented)'" :aria-pressed="isIn(p)" @click="put(p)"><CollabAvatar :person="p" size="xs" aria-hidden="true" /><bdi>{{ p.me ? $t('flow.me') : p.name || p.initials }}</bdi><UIcon v-if="isIn(p)" name="i-lucide-check" class="size-3.5" /></button>
          </div>
          <p id="flow-members-hint" class="mt-2 text-[13px] text-(--ui-text-muted)">{{ $t('flow.membersHint') }}</p>
        </div>
      </form>
    </template>
    <template #footer>
      <UButton type="submit" form="flow-project" color="neutral" :disabled="!name.trim()">{{ project ? $t('common.save') : $t('flow.createProject') }}</UButton>
      <UButton color="neutral" variant="ghost" @click="open = false">{{ $t('common.cancel') }}</UButton>
    </template>
  </UModal>
</template>

<style scoped>
.flow-pill { display: inline-flex; min-height: 36px; align-items: center; gap: 7px; border-radius: 999px; padding: 0 14px; font-size: 14px; font-weight: 500; transition: background-color 0.15s; }
</style>
