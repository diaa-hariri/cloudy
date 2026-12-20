<script setup lang="ts">
import { intlLocale } from '~~/i18n/plurals'
import type { LensFace, LensPerson } from '~/utils/types'

// Review the faces of a person (or the ones nobody was recognised in): select faces, then move them to
// someone else, take them off this person, or make one the person's picture.
const props = defineProps<{ person: LensPerson | 'unassigned' }>()
const emit = defineEmits<{ changed: []; open: [assetId: string] }>()
const lens = useLens()
const toast = useToast()
const offerUndo = useFaceUndo()
// The last change with Undo in the toolbar too: this list is often inside a dialog, out of the toasts' reach.
const undoNote = ref<{ title: string; token: string } | null>(null)
function noteUndo(title: string, token: string) {
  undoNote.value = { title, token }
  offerUndo(title, token, () => {
    undoNote.value = null
    load().then(() => emit('changed'))
  })
}
async function undoInline() {
  const note = undoNote.value
  undoNote.value = null
  if (!note) return
  try {
    await lens.undoFaces(note.token)
    toast.add({ title: t('lens.faces.undone'), color: 'neutral' })
    await load()
    emit('changed')
  } catch (e) {
    toast.add({ title: errorText(e), color: 'error' })
  }
}
const errorText = useErrorText()
const { t, locale } = useI18n()

const id = computed(() => (props.person === 'unassigned' ? 'unassigned' : props.person.id))
const faces = ref<LensFace[] | null>(null)
const more = ref(false)
const busy = ref(false)
const selected = ref(new Set<string>())
const picking = ref(false)

async function load(reset = true) {
  const offset = reset ? 0 : faces.value?.length ?? 0
  const page = await lens.personFaces(id.value, offset).catch(() => ({ faces: [] as LensFace[], more: false }))
  faces.value = reset ? page.faces : [...(faces.value ?? []), ...page.faces]
  more.value = page.more
  if (reset) selected.value = new Set()
}
onMounted(load)
watch(id, () => load())
const sentinel = ref<HTMLElement>()
useIntersection(sentinel, () => more.value && load(false))

function toggle(face: LensFace) {
  const next = new Set(selected.value)
  if (next.has(face.id)) next.delete(face.id)
  else next.add(face.id)
  selected.value = next
}
async function assign(target: { person?: string | null; name?: string | null }) {
  busy.value = true
  picking.value = false
  try {
    const ids = [...selected.value]
    const answer = await lens.assignFaces(ids, target)
    noteUndo(
      answer.person ? t('lens.people.moved', { count: ids.length, name: answer.person.name || t('lens.people.unnamed') }) : t('lens.people.removed', { count: ids.length }),
      answer.undo,
    )
    await load()
    emit('changed')
  } catch (e) {
    toast.add({ title: errorText(e), color: 'error' })
  } finally {
    busy.value = false
  }
}
async function reject() {
  busy.value = true
  try {
    const ids = [...selected.value]
    const answer = await lens.rejectFaces(ids)
    noteUndo(t('lens.faces.rejected', { count: ids.length }), answer.undo)
    await load()
    emit('changed')
  } catch (e) {
    toast.add({ title: errorText(e), color: 'error' })
  } finally {
    busy.value = false
  }
}
async function makeCover() {
  if (props.person === 'unassigned') return
  const [face] = selected.value
  if (!face) return
  try {
    const answer = await lens.updatePerson(props.person.id, { cover_face: face })
    if (answer.undo) offerUndo(t('lens.people.coverSet'), answer.undo, () => emit('changed'))
    else toast.add({ title: t('lens.people.coverSet'), color: 'success' })
    selected.value = new Set()
    emit('changed')
  } catch (e) {
    toast.add({ title: errorText(e), color: 'error' })
  }
}
</script>

<template>
  <div>
    <div class="sticky top-0 z-10 -mx-1 mb-3 flex min-h-10 flex-wrap items-center gap-2 bg-(--ui-bg) px-1 py-1">
      <template v-if="selected.size">
        <UButton icon="i-lucide-x" size="sm" color="neutral" variant="ghost" :aria-label="$t('lens.clearSelection')" @click="selected = new Set()" />
        <p class="me-auto text-sm font-medium" aria-live="polite">{{ $t('lens.people.facesSelected', { count: selected.size }) }}</p>
        <UButton size="sm" icon="i-lucide-user-round-cog" :loading="busy" @click="picking = true">{{ $t('lens.people.moveTo') }}</UButton>
        <UButton v-if="person !== 'unassigned'" size="sm" color="neutral" variant="outline" icon="i-lucide-user-round-x" :loading="busy" @click="assign({ person: null })">{{ $t('lens.people.notThisPerson') }}</UButton>
        <UButton size="sm" color="neutral" variant="outline" icon="i-lucide-scan-line" :loading="busy" @click="reject">{{ $t('lens.faces.notAFace') }}</UButton>
        <UButton v-if="person !== 'unassigned' && selected.size === 1" size="sm" color="neutral" variant="ghost" icon="i-lucide-image-up" @click="makeCover">{{ $t('lens.people.useAsCover') }}</UButton>
      </template>
      <p v-else-if="undoNote" class="flex min-w-0 items-center gap-2 text-sm text-(--ui-text-muted)" role="status">
        <span class="truncate">{{ undoNote.title }}</span>
        <UButton size="xs" color="neutral" variant="link" icon="i-lucide-undo-2" @click="undoInline">{{ $t('lens.faces.undo') }}</UButton>
      </p>
      <p v-else class="text-sm text-(--ui-text-muted)">{{ person === 'unassigned' ? $t('lens.people.unassignedHint') : $t('lens.people.facesHint') }}</p>
    </div>
    <div v-if="!faces" class="flex justify-center py-10" role="status"><UIcon name="i-lucide-loader-circle" class="size-5 animate-spin text-(--ui-text-muted)" /></div>
    <p v-else-if="!faces.length" class="py-10 text-center text-sm text-(--ui-text-muted)">{{ $t('lens.people.noFaces') }}</p>
    <ul v-else class="grid grid-cols-[repeat(auto-fill,minmax(6.5rem,1fr))] gap-3">
      <li v-for="face in faces" :key="face.id" class="group relative">
        <button
          type="button"
          class="grid aspect-square w-full place-items-center overflow-hidden rounded-2xl bg-(--ui-bg-elevated) outline-none transition-[transform,box-shadow] focus-visible:ring-2 focus-visible:ring-(--ui-primary)"
          :class="selected.has(face.id) ? 'scale-[0.92] ring-3 ring-(--ui-primary)' : ''"
          :aria-pressed="selected.has(face.id)"
          :aria-label="$t('lens.people.faceFrom', { date: new Date(face.taken_at).toLocaleDateString(intlLocale(locale)) })"
          @click="toggle(face)"
        >
          <img v-if="face.thumb" :src="face.thumb" alt="" loading="lazy" class="size-full object-cover">
          <UIcon v-else name="i-lucide-user-round" class="size-8 text-(--ui-text-dimmed)" />
        </button>
        <UIcon v-if="selected.has(face.id)" name="i-lucide-circle-check" class="absolute end-1 top-1 size-5 rounded-full bg-white text-(--ui-primary)" />
        <UBadge v-else-if="face.manual" color="neutral" variant="solid" size="sm" class="absolute bottom-1 start-1 opacity-80">{{ $t('lens.people.manual') }}</UBadge>
        <UButton
          icon="i-lucide-image"
          size="xs"
          color="neutral"
          variant="solid"
          class="absolute end-1 bottom-1 opacity-0 transition-opacity group-hover:opacity-100 focus-visible:opacity-100"
          :aria-label="$t('lens.people.openPhoto')"
          @click="emit('open', face.asset)"
        />
      </li>
    </ul>
    <div ref="sentinel" class="h-4" />
    <LensPersonPicker
      v-if="picking"
      :title="$t('lens.people.moveTitle', { count: selected.size })"
      :exclude="person === 'unassigned' ? [] : [person.id]"
      @close="picking = false"
      @pick="(target) => assign(target.person ? { person: target.person } : { name: target.name ?? null })"
    />
  </div>
</template>
