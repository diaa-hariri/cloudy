<script setup lang="ts">
import type { FlowTask } from '~/utils/types'

// One task (design "Flow"): its circle, title and what is known about it, who does it, and the sun, which puts it in
// My Day or takes it out.
const props = defineProps<{ task: FlowTask; selected?: boolean; hideProject?: boolean; hideSprint?: boolean }>()
const emit = defineEmits<{ toggle: []; open: []; day: [] }>()
const { projectMap, sprints, today, rests } = useFlow()
const text = useFlowText()
const { say } = useWords()
const project = computed(() => {
  const p = props.task.project ? projectMap.value.get(props.task.project) : null
  return p && !p.deleted ? p : null
})
const sprint = computed(() => (props.task.sprint && !rests(props.task) ? sprints.value.find((s) => s.id === props.task.sprint && s.state !== 'ended') : null))
const late = computed(() => !props.task.done_at && !!props.task.scheduled_on && props.task.scheduled_on < today.value)
const isIn = computed(() => inDay(props.task, today.value))
const ticked = ref(false)
function toggle() {
  ticked.value = !props.task.done_at
  emit('toggle')
}
</script>

<template>
  <li class="flow-row flex items-start gap-1 rounded-2xl pe-2" :class="selected ? 'bg-(--app-tint)' : 'hover:bg-(--ui-bg-elevated)/60'">
    <button type="button" class="flex size-12 shrink-0 items-center justify-center rounded-full" :aria-label="task.done_at ? $t('flow.reopenOf', { title: say(task, 'title') }) : $t('flow.doneOf', { title: say(task, 'title') })" @click="toggle">
      <span v-if="task.done_at" class="flex size-[22px] items-center justify-center rounded-full bg-(--cloudy-flow-work) text-(--ui-bg)" :class="ticked ? 'mi-cb' : ''"><UIcon name="i-lucide-check" class="size-3.5" /></span>
      <span v-else class="size-[22px] rounded-full border-2 border-(--ui-text-dimmed)" />
    </button>
    <button type="button" class="flex min-h-14 min-w-0 flex-1 flex-col justify-center py-2.5 text-start" @click="emit('open')">
      <span class="text-[15.5px] font-medium leading-snug [overflow-wrap:anywhere]" :class="task.done_at ? 'text-(--ui-text-muted) line-through' : 'text-(--ui-text-highlighted)'"><bdi>{{ say(task, 'title') }}</bdi></span>
      <span class="mt-0.5 flex flex-wrap items-center gap-x-2.5 gap-y-0.5 text-[13px] text-(--ui-text-muted) empty:hidden">
        <span v-if="task.owner" class="truncate font-medium text-(--ui-text)"><bdi>{{ $t('flow.from', { name: task.owner.name.split(' ')[0] }) }}</bdi></span>
        <span v-if="project && !hideProject" class="inline-flex min-w-0 items-center gap-1.5"><span class="size-2 shrink-0 rounded-[3px]" :style="{ background: flowColor(project.color) }" aria-hidden="true" /><span class="truncate"><bdi>{{ say(project, 'name') }}</bdi></span></span>
        <span v-if="task.scheduled_on" :class="late ? 'font-medium text-(--fg-err)' : task.scheduled_on === today && !task.done_at ? 'font-medium text-(--app-on-tint)' : ''">{{ text.day(task.scheduled_on) }}</span>
        <span v-if="task.priority" class="inline-flex items-center gap-1 font-semibold" :class="task.priority === 2 ? 'text-(--fg-err)' : 'text-(--cloudy-flow-sun-text)'"><UIcon name="i-lucide-flag" class="size-3.5" />{{ $t(`flow.priority.${task.priority}`) }}</span>
        <span v-if="task.status !== 'todo'" class="inline-flex min-w-0 items-center gap-1.5 font-medium text-(--ui-text)"><FlowStatusDot :id="task.status" /><bdi class="truncate">{{ text.status(task.status) }}</bdi></span>
        <span v-if="sprint && !hideSprint" class="inline-flex items-center gap-1"><UIcon name="i-cloudy-track" class="size-3.5" />{{ $t('flow.sprint.title', { n: sprint.number }) }}</span>
        <span v-if="task.in_other_sprint && !rests(task)" class="inline-flex items-center gap-1"><UIcon name="i-cloudy-track" class="size-3.5" />{{ $t('flow.inOtherSprint') }}</span>
        <UIcon v-if="task.note" name="i-lucide-text" class="size-3.5" :aria-label="$t('flow.note')" />
        <span v-if="task.messages" class="inline-flex items-center gap-1"><UIcon name="i-lucide-message-circle" class="size-3.5" /><span aria-hidden="true">{{ task.messages }}</span><span class="sr-only">{{ $t('flow.talk.count', { count: task.messages }, task.messages) }}</span></span>
      </span>
    </button>
    <FlowPeople v-if="task.assignees.length" :people="task.assignees" class="h-14" />
    <button v-if="!task.deleted && !rests(task)" type="button" class="flex size-12 shrink-0 items-center justify-center self-start mt-1 rounded-full" :class="isIn ? 'text-(--cloudy-flow-sun) hover:bg-(--cloudy-flow-sun-tint)' : 'text-(--ui-text-dimmed) hover:bg-(--ui-bg-elevated)'" :aria-label="$t('flow.dayOf', { title: say(task, 'title') })" :aria-pressed="isIn" @click="emit('day')"><UIcon name="i-lucide-sun" class="size-5" /></button>
  </li>
</template>

<style scoped>
/* Rows outside the screen are not laid out: long lists stay light. */
.flow-row { content-visibility: auto; contain-intrinsic-size: auto 64px; }
</style>
