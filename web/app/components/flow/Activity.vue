<script setup lang="ts">
import type { FlowEntry, FlowFile, FlowTask, Person } from '~/utils/types'

// What the task's people write to each other, with files; below it, what happened to the task, the last three first.
// Read when the editor opens, then each time the task says something is new.
const props = defineProps<{ task: FlowTask }>()
const ICONS: Record<string, string> = { status: 'i-lucide-circle-dot', done: 'i-lucide-circle-check', reopened: 'i-lucide-rotate-ccw', assigned: 'i-lucide-user-plus', unassigned: 'i-lucide-user-minus' }
const { t, locale } = useI18n()
const { say } = useWords()
const talk = useFlowActivity()
const text = useFlowText()
const moments = useMoments()
const f = useFormat()
const toast = useToast()
const errorText = useErrorText()
const failed = ref(false)
const loadingMore = ref(false)
// Kept when the editor closes: leaving it loses nothing.
const draft = computed({ get: () => talk.draft(props.task.id).text, set: (text) => talk.keep(props.task.id, { text }) })
const files = computed({ get: () => talk.draft(props.task.id).files, set: (files) => talk.keep(props.task.id, { files }) })
const over = ref(false)
const viewing = shallowRef<FlowFile | null>(null)
const list = useTemplateRef<HTMLElement>('list')
const chooser = useTemplateRef<HTMLInputElement>('chooser')
const page = computed(() => talk.page(props.task.id))
const outgoing = computed(() => talk.outgoing(props.task.id))
const MAX_FILES = 10
const all = ref(false)
const events = computed(() => (page.value?.events.entries ?? []).filter((e) => ICONS[e.kind]).reverse())
const earlierEvents = () => talk.earlier(props.task.id, 'event').catch((e) => toast.add({ title: errorText(e), color: 'error' }))

const atEnd = () => !list.value || list.value.scrollHeight - list.value.scrollTop - list.value.clientHeight < 60
const toEnd = () => nextTick(() => { if (list.value) list.value.scrollTop = list.value.scrollHeight })
async function load() {
  const id = props.task.id
  const follow = !page.value || atEnd()
  try {
    await talk.load(id)
    failed.value = false
    if (follow) toEnd()
  } catch {
    failed.value = !page.value
  }
}
watch(() => props.task.id, (id) => {
  talk.showing.value = id
  all.value = false
  void load()
  toEnd()
}, { immediate: true })
watch(() => props.task.activity, (now) => { if (now > (page.value?.at ?? -1)) void load() })
watch(viewing, (v) => { if (!v) return; const id = v.id; const stop = watch(page, () => { const now = page.value?.entries.flatMap((e) => e.attachments).find((x) => x.id === id); if (now && viewing.value?.id === id) viewing.value = now; else stop() }) })
async function earlier() {
  loadingMore.value = true
  const from = list.value ? list.value.scrollHeight - list.value.scrollTop : 0
  await talk.earlier(props.task.id).catch((e) => toast.add({ title: errorText(e), color: 'error' }))
  loadingMore.value = false
  nextTick(() => { if (list.value) list.value.scrollTop = list.value.scrollHeight - from }) // what was read stays in place
}

function attach(chosen: Iterable<File>) {
  const added = [...chosen].filter((x) => x.size > 0)
  if (files.value.length + added.length > MAX_FILES) toast.add({ title: t('flow.talk.tooManyFiles', { count: MAX_FILES }), color: 'warning' })
  files.value = [...files.value, ...added.map((file) => ({ file, url: file.type.startsWith('image/') ? URL.createObjectURL(file) : null }))].slice(0, MAX_FILES)
}
function detach(n: number) {
  const url = files.value[n]?.url
  if (url) URL.revokeObjectURL(url)
  files.value = files.value.filter((_, i) => i !== n)
}
function clearFiles() {
  for (const x of files.value) if (x.url) URL.revokeObjectURL(x.url)
  files.value = []
}
function onChoose(e: Event) {
  const field = e.target as HTMLInputElement
  attach(field.files ?? [])
  field.value = ''
}
function onPaste(e: ClipboardEvent) {
  if (!e.clipboardData?.files.length) return
  e.preventDefault()
  attach(e.clipboardData.files)
}
function onDrop(e: DragEvent) {
  over.value = false
  attach(e.dataTransfer?.files ?? [])
}
function send() {
  const words = draft.value.trim()
  if (!words && !files.value.length) return
  talk.send(props.task.id, words, files.value.map((x) => x.file))
  draft.value = ''
  clearFiles()
  toEnd()
}
function onEnter(e: KeyboardEvent) {
  if (e.shiftKey || e.isComposing || window.matchMedia('(pointer: coarse)').matches) return
  e.preventDefault()
  send()
}
onBeforeUnmount(() => (talk.showing.value = null))

const name = (p: Person) => (p.me ? t('flow.me') : p.name || p.initials || t('flow.talk.someone'))
const names = (list: Person[]) => new Intl.ListFormat(locale.value, { type: 'conjunction' }).format(list.map((p) => (p.me ? t('flow.talk.you') : name(p))))
function happened(e: FlowEntry) {
  const status = e.status ? text.status(e.status, e.status_name) : ''
  return t(`flow.talk.${e.author.me ? 'mine' : 'theirs'}.${e.kind}`, { name: name(e.author), status, people: names(e.people) })
}
const when = (iso: string) => (isoDay(new Date(iso)) === isoDay(new Date()) ? new Date(iso).toLocaleTimeString(locale.value === 'ar' ? 'ar-u-nu-latn' : locale.value, { hour: 'numeric', minute: '2-digit' }) : moments.instant(iso))
async function remove(e: FlowEntry) {
  const id = props.task.id
  try {
    await talk.remove(id, e, true)
    toast.add({ title: t('flow.talk.deleted'), icon: 'i-lucide-trash-2', duration: 5000, actions: [{ label: t('common.undo'), onClick: () => { void talk.remove(id, e, false).catch((x) => toast.add({ title: errorText(x), color: 'error' })) } }] })
  } catch (x) {
    toast.add({ title: errorText(x), color: 'error' })
  }
}
</script>

<template>
  <div class="flex flex-col gap-4">
    <section class="flex flex-col gap-3 border-t border-(--ui-border) pt-4" aria-labelledby="flow-talk" @dragover.prevent="over = true" @dragleave="over = false" @drop.prevent="onDrop">
      <h3 id="flow-talk" class="text-[13px] font-semibold text-(--ui-text-muted)">{{ $t('flow.talk.chat') }}</h3>
      <div v-if="failed && !page" class="flex items-center gap-3 text-[14px] text-(--ui-text-muted)">{{ $t('common.loadFailed') }}<UButton size="sm" color="neutral" variant="outline" @click="load">{{ $t('common.retry') }}</UButton></div>
      <div v-else-if="!page" class="sk h-14 rounded-2xl bg-(--ui-bg-elevated)" role="status" :aria-label="$t('common.loading')" />
      <p v-if="page && !page.entries.length && !outgoing.length" class="text-[14px] text-(--ui-text-muted)">{{ task.assignees.length || !task.mine ? $t('flow.talk.empty') : $t('flow.talk.emptyAlone') }}</p>
      <div v-if="page?.entries.length || outgoing.length" ref="list" class="-mx-1 max-h-[420px] overflow-y-auto overscroll-contain px-1" tabindex="0" role="log" :aria-label="$t('flow.talk.chat')">
        <div v-if="page?.more" class="pb-3 text-center"><UButton size="sm" color="neutral" variant="ghost" :loading="loadingMore" @click="earlier">{{ $t('flow.talk.earlier') }}</UButton></div>
        <ol class="flex flex-col gap-3.5">
          <li v-for="e in page?.entries" :key="e.id" class="group flex items-start gap-2.5">
              <CollabAvatar :person="e.author" size="sm" aria-hidden="true" class="mt-0.5" />
              <div class="min-w-0 flex-1">
                <p class="flex min-h-6 items-center gap-2 text-[13px]"><bdi class="truncate font-semibold text-(--ui-text-highlighted)">{{ name(e.author) }}</bdi><time :datetime="e.at" class="shrink-0 text-(--ui-text-muted)">{{ when(e.at) }}</time><UButton v-if="e.author.me" size="xs" color="neutral" variant="ghost" icon="i-lucide-trash-2" class="ms-auto opacity-0 focus-visible:opacity-100 group-hover:opacity-100 pointer-coarse:opacity-100" :aria-label="$t('flow.talk.delete')" @click="remove(e)" /></p>
                <p v-if="e.text" class="w-fit max-w-full whitespace-pre-wrap rounded-2xl rounded-ss-md px-3 py-2 text-[14.5px] leading-snug text-(--ui-text-highlighted) [overflow-wrap:anywhere]" :class="e.author.me ? 'bg-(--app-tint)' : 'bg-(--ui-bg-elevated)'" dir="auto">{{ say(e, 'text') }}</p>
                <Translation v-if="e.text" app="flow" kind="message" :row="e" field="text" :can-edit="!!e.author.me" class="mt-0.5" />
                <div v-if="e.attachments.length" class="mt-1.5 flex flex-col gap-1.5"><FlowAttachment v-for="x in e.attachments" :key="x.id" :file="x" @open="viewing = x" /></div>
              </div>
            </li>
          <li v-for="m in outgoing" :key="m.id" class="flex flex-col items-start gap-1.5 ps-[38px]">
            <p v-if="m.text" class="w-fit max-w-full whitespace-pre-wrap rounded-2xl rounded-ss-md bg-(--app-tint) px-3 py-2 text-[14.5px] leading-snug text-(--ui-text-highlighted) [overflow-wrap:anywhere]" dir="auto">{{ m.text }}</p>
            <template v-for="x in m.files" :key="x.id">
              <img v-if="x.url" :src="x.url" :alt="x.file.name" class="max-h-44 max-w-60 rounded-xl object-cover">
              <span v-else class="flex max-w-full items-center gap-2 text-[14px]"><DriveIcon :node="{ kind: 'file', name: x.file.name, content_type: x.file.type }" size="xs" /><bdi class="truncate">{{ x.file.name }}</bdi></span>
            </template>
            <div v-if="m.error" class="flex flex-wrap items-center gap-2 text-[13px] text-(--fg-err)" role="alert"><UIcon name="i-lucide-circle-alert" class="size-4 shrink-0" />{{ m.error }}<UButton size="xs" color="neutral" variant="outline" @click="talk.again(m.id)">{{ $t('common.retry') }}</UButton><UButton size="xs" color="neutral" variant="ghost" @click="talk.discard(m.id)">{{ $t('flow.talk.discard') }}</UButton></div>
            <p v-else class="flex items-center gap-1.5 text-[12.5px] text-(--ui-text-muted)"><UIcon name="i-lucide-clock" class="size-3.5" />{{ $t('flow.talk.sending') }}<template v-if="m.files.length"> · {{ f.number(Math.round(m.files.reduce((n, x) => n + talk.progress(x.id), 0) / m.files.length)) }} %</template></p>
          </li>
        </ol>
      </div>

      <form class="rounded-2xl border bg-(--ui-bg) p-1.5 has-[textarea:focus-visible]:outline-2 outline-offset-2 outline-(--cloudy-focus)" :class="over ? 'border-(--app-accent) bg-(--app-tint)' : 'border-(--ui-border)'" @submit.prevent="send">
        <ul v-if="files.length" class="flex flex-wrap gap-2 p-1.5">
          <li v-for="(x, n) in files" :key="n" class="relative">
            <img v-if="x.url" :src="x.url" :alt="x.file.name" class="size-16 rounded-lg object-cover">
            <span v-else class="flex h-16 max-w-44 items-center gap-2 rounded-lg bg-(--ui-bg-elevated) ps-2 pe-7 text-[13px]"><DriveIcon :node="{ kind: 'file', name: x.file.name, content_type: x.file.type }" size="xs" /><bdi class="truncate">{{ x.file.name }}</bdi></span>
            <UButton type="button" size="xs" color="neutral" variant="solid" icon="i-lucide-x" class="absolute -end-1.5 -top-1.5 rounded-full" :aria-label="$t('flow.talk.removeFile', { name: x.file.name })" @click="detach(n)" />
          </li>
        </ul>
        <div class="flex items-end gap-1">
          <UButton type="button" color="neutral" variant="ghost" icon="i-lucide-paperclip" class="size-10 justify-center" :aria-label="$t('flow.talk.attach')" @click="chooser?.click()" />
          <input ref="chooser" type="file" multiple class="hidden" data-flow-files @change="onChoose">
          <UTextarea v-model="draft" :rows="1" autoresize :maxrows="6" maxlength="5000" variant="none" class="min-w-0 flex-1" :ui="{ base: 'px-1 py-2 text-[15px] outline-none!' }" :placeholder="$t('flow.talk.write')" :aria-label="$t('flow.talk.write')" :dir="draft ? 'auto' : undefined" @keydown.enter="onEnter" @paste="onPaste" />
          <UButton type="submit" color="neutral" icon="i-lucide-arrow-up" class="size-10 justify-center rounded-full" :disabled="!draft.trim() && !files.length" :aria-label="$t('flow.talk.send')" />
        </div>
      </form>
      <LazyFlowViewer v-if="viewing" :file="viewing" @close="viewing = null" />
    </section>
    <section v-if="events.length" class="flex flex-col gap-1.5" aria-labelledby="flow-activity">
      <h3 id="flow-activity" class="text-[12.5px] font-semibold text-(--ui-text-muted)">{{ $t('flow.talk.title') }}</h3>
      <ol id="flow-events" class="flex flex-col gap-1.5" :class="all ? 'max-h-72 overflow-y-auto overscroll-contain' : ''" :tabindex="all ? 0 : undefined">
        <li v-for="e in all ? events : events.slice(0, 3)" :key="e.id" class="flex items-start gap-2 text-[12.5px] leading-snug text-(--ui-text-muted)"><UIcon :name="ICONS[e.kind]!" class="mt-px size-3.5 shrink-0" /><span class="min-w-0 [overflow-wrap:anywhere]">{{ happened(e) }} · <time :datetime="e.at">{{ when(e.at) }}</time></span></li>
        <li v-if="all && page?.events.more"><UButton size="xs" color="neutral" variant="ghost" loading-auto @click="earlierEvents">{{ $t('flow.talk.earlier') }}</UButton></li>
      </ol>
      <button v-if="events.length > 3" type="button" class="-ms-1 flex min-h-9 items-center gap-1 self-start rounded-lg px-1 text-[12.5px] font-medium text-(--ui-text) hover:underline" :aria-expanded="all" aria-controls="flow-events" @click="all = !all">{{ all ? $t('flow.talk.less') : $t('flow.more') }}<UIcon name="i-lucide-chevron-down" class="size-4 transition-transform" :class="all ? 'rotate-180' : ''" /></button>
    </section>
  </div>
</template>
