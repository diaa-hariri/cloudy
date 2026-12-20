<script setup lang="ts">
import type { LensPerson } from '~/utils/types'

// One person: their photos and videos as a timeline (newest first, by month), with naming, favourite,
// hide, merge and face review. /lens/people/unassigned lists the faces nobody was recognised in.
definePageMeta({ layout: 'app' })
const route = useRoute()
const { t } = useI18n()
const { number: fmtNumber } = useFormat()
const lens = useLens()
const toast = useToast()
const errorText = useErrorText()

const id = computed(() => String(route.params.id))
const unassigned = computed(() => id.value === 'unassigned')
const person = ref<LensPerson | null>(null)
const failed = ref(false)
useHead({ title: () => `${unassigned.value ? t('lens.people.unassignedPage') : person.value?.name || t('lens.people.unnamed')} · ${t('apps.lens.name')}` })

async function load() {
  if (unassigned.value) return
  try {
    person.value = await lens.person(id.value)
    failed.value = false
  } catch {
    failed.value = true
  }
}
onMounted(load)
watch(id, load)
watch(lens.revision, load)

const editing = ref(false)
const draft = ref('')
function startEdit() {
  draft.value = person.value?.name ?? ''
  editing.value = true
  nextTick(() => document.getElementById('person-name')?.focus())
}
async function save(body: { name?: string | null; hidden?: boolean; favorite?: boolean; cover_auto?: boolean }) {
  if (!person.value) return
  try {
    person.value = await lens.updatePerson(person.value.id, body)
  } catch (e) {
    toast.add({ title: errorText(e), color: 'error' })
  }
}
async function saveName() {
  if (!editing.value) return
  editing.value = false
  const name = draft.value.trim()
  if (name !== person.value?.name) await save({ name: name || null })
}

const managing = ref(false)
const merging = ref(false)
async function mergeWith(target: { people?: string[] }) {
  merging.value = false
  if (!person.value || !target.people?.length) return
  try {
    person.value = await lens.mergePeople(person.value.id, target.people)
    toast.add({ title: t('lens.people.merged', { count: target.people.length + 1 }), color: 'success' })
    lens.changed()
  } catch (e) {
    toast.add({ title: errorText(e), color: 'error' })
  }
}
function onFacesChanged() {
  lens.changed()
  load()
}

// Corrections from the person's photos (selection bar): this person's face in each chosen photo leaves the
// person, moves to someone else or to a new person, or becomes the picture. Photos and the other people in
// them never change; every change but the picture can be undone for 15 minutes.
const offerUndo = useFaceUndo()
const correcting = ref<{ ids: string[]; clear: () => void } | null>(null)
const correctMode = ref<'remove' | 'move' | 'new' | null>(null)
const newName = ref('')
const working = ref(false)
function startCorrect(mode: 'remove' | 'move' | 'new', ids: string[], clear: () => void) {
  correcting.value = { ids, clear }
  newName.value = ''
  // One photo is taken off at once (Undo is in the toast); several are confirmed first.
  if (mode === 'remove' && ids.length === 1) return correct('remove')
  correctMode.value = mode
}
async function correct(action: 'remove' | 'move' | 'new' | 'cover', target?: { person?: string; name?: string }, pick?: { ids: string[]; clear: () => void }) {
  const job = pick ?? correcting.value
  if (!person.value || !job) return
  correctMode.value = null
  working.value = true
  try {
    const answer = await lens.correctPerson(person.value.id, { ids: job.ids, action, target: target?.person, name: target?.name })
    job.clear()
    if (action === 'cover') {
      if (answer.person) person.value = answer.person
      if (answer.undo) offerUndo(t('lens.people.coverChosen'), answer.undo, load)
      else toast.add({ title: t('lens.people.coverChosen'), color: 'success', icon: 'i-lucide-image' })
    } else {
      const count = answer.assets ?? job.ids.length
      const name = answer.person?.name || t('lens.people.unnamed')
      const title = action === 'remove' ? t('lens.people.correctedRemoved', { count }) : t('lens.people.correctedMoved', { count, name })
      if (answer.undo) offerUndo(title, answer.undo, load)
      // The person may be gone (every face corrected): back to People.
      if (answer.source === null) return navigateTo('/lens/people')
      if (answer.source) person.value = answer.source
    }
    lens.changed()
  } catch (e) {
    toast.add({ title: errorText(e), color: 'error' })
  } finally {
    working.value = false
    correcting.value = null
  }
}
// "Check this group" (the user's request, never automatic) runs on the server in the background: the page shows
// its real progress, can be left and reopened, and offers Undo once it has finished.
const review = ref<import('~/utils/types').LensReview | null>(null)
let reviewTimer: ReturnType<typeof setTimeout> | null = null
const reviewPercent = computed(() => {
  const r = review.value
  if (!r?.active) return 100
  if (r.state === 'applying' || r.state === 'finishing') return 99
  return r.total ? Math.min(98, Math.floor(((r.done ?? 0) / r.total) * 100)) : 0
})
async function followReview(first = false) {
  if (reviewTimer) clearTimeout(reviewTimer)
  if (unassigned.value) return
  const wasActive = review.value?.active
  try {
    review.value = await lens.reviewStatus(id.value)
  } catch {
    if (!first) reviewTimer = setTimeout(followReview, 4000)
    return
  }
  if (review.value.active) reviewTimer = setTimeout(followReview, 1500)
  else if (wasActive) {
    lens.changed()
    load()
  }
}
onMounted(() => followReview(true))
watch(id, () => { review.value = null; followReview(true) })
onBeforeUnmount(() => { if (reviewTimer) clearTimeout(reviewTimer) })
async function reviewGroup() {
  if (!person.value) return
  try {
    review.value = await lens.reviewPerson(person.value.id)
    followReview()
  } catch (e) {
    toast.add({ title: errorText(e), color: 'error' })
  }
}
async function undoReview() {
  const run = review.value?.run
  if (!run) return
  working.value = true
  try {
    await lens.undoReview(run)
    toast.add({ title: t('lens.faces.undone'), color: 'neutral' })
    review.value = null
    lens.changed()
    load()
  } catch (e) {
    toast.add({ title: errorText(e), color: 'error' })
  } finally {
    working.value = false
  }
}
async function dismissReview() {
  const run = review.value?.run
  review.value = null
  if (run) await lens.dismissReview(run).catch(() => {})
}
async function resetCover() {
  if (!person.value) return
  try {
    const answer = await lens.updatePerson(person.value.id, { cover_auto: true })
    person.value = answer
    if (answer.undo) offerUndo(t('lens.people.coverReset'), answer.undo, load)
    else toast.add({ title: t('lens.people.coverReset'), color: 'neutral', icon: 'i-lucide-sparkles' })
  } catch (e) {
    toast.add({ title: errorText(e), color: 'error' })
  }
}

// Faces open their photo in the viewer.
const viewing = ref<import('~/utils/types').LensAsset | null>(null)
async function openAsset(assetId: string) {
  const { items } = await lens.views([assetId]).catch(() => ({ items: [] }))
  viewing.value = items[0] ?? null
}
// Back to where the person was opened from (Explore, People, search), with its scroll position.
function goBack() {
  if (window.history.state?.back) useRouter().back()
  else navigateTo('/lens/people')
}
</script>

<template>
  <LensGate>
    <template v-if="unassigned">
      <LensFrame>
        <template #toolbar>
          <UButton icon="i-lucide-arrow-left" color="neutral" variant="ghost" class="rtl:rotate-180" to="/lens/people" :aria-label="$t('lens.nav.people')" />
          <h1 class="me-auto">{{ $t('lens.people.unassignedPage') }}</h1>
        </template>
        <LensFaceManager person="unassigned" @changed="lens.changed()" @open="openAsset" />
        <LensViewer v-if="viewing" :asset="viewing" :list="[viewing]" view="timeline" :album-id="null" @close="viewing = null" @changed="lens.changed()" />
      </LensFrame>
    </template>
    <div v-else-if="failed" class="py-24 text-center text-sm text-(--ui-text-muted)">
      {{ $t('lens.people.notFound') }}
      <div class="mt-4"><UButton color="neutral" variant="outline" to="/lens/people">{{ $t('lens.nav.people') }}</UButton></div>
    </div>
    <LensLibrary v-else view="person" :album-id="id" :title="person?.name || $t('lens.people.unnamed')" focus>
      <template #title>
        <span class="flex items-center gap-2">
          <UButton icon="i-lucide-arrow-left" size="sm" color="neutral" variant="ghost" class="-ms-2 rtl:rotate-180" :aria-label="$t('common.back')" @click="goBack" />
          {{ person?.name || $t('lens.people.unnamed') }}
        </span>
      </template>
      <template #actions>
        <UButton v-if="person" color="neutral" variant="ghost" square :aria-label="person.favorite ? $t('lens.people.unfavorite') : $t('lens.people.favorite')" :aria-pressed="person.favorite" @click="save({ favorite: !person.favorite })">
          <UIcon name="i-lucide-star" class="size-5" :class="person.favorite ? 'fill-amber-400 text-amber-400' : ''" />
        </UButton>
        <UButton icon="i-lucide-scan-face" color="neutral" variant="ghost" @click="managing = true"><span class="hidden md:inline">{{ $t('lens.people.manageFaces') }}</span></UButton>
        <UDropdownMenu
          :modal="false"
          v-if="person"
          :items="[[
            { label: $t('lens.people.rename'), icon: 'i-lucide-pencil', onSelect: startEdit },
            { label: $t('lens.people.mergeWith'), icon: 'i-lucide-merge', onSelect: () => (merging = true) },
            ...(person.cover === 'manual' ? [{ label: $t('lens.people.coverAuto'), icon: 'i-lucide-sparkles', onSelect: resetCover }] : []),
            { label: $t('lens.people.reviewGroup'), icon: 'i-lucide-scan-search', disabled: !!review?.active, onSelect: reviewGroup },
            { label: person.hidden ? $t('lens.people.unhide') : $t('lens.people.hide'), icon: person.hidden ? 'i-lucide-eye' : 'i-lucide-eye-off', onSelect: () => save({ hidden: !person!.hidden }) },
          ]]"
          :content="{ align: 'end' }"
        >
          <UButton icon="i-lucide-ellipsis-vertical" color="neutral" variant="ghost" :aria-label="$t('lens.viewer.more')" />
        </UDropdownMenu>
      </template>
      <template #selection-actions="{ ids, clear }">
        <UButton icon="i-lucide-user-x" color="neutral" variant="ghost" class="hidden sm:inline-flex" :loading="working" :aria-label="$t('lens.people.notThisPersonAction')" @click="startCorrect('remove', ids, clear)"><span class="hidden lg:inline">{{ $t('lens.people.notThisPersonAction') }}</span></UButton>
        <UDropdownMenu
          :modal="false"
          :items="[[
            { label: $t('lens.people.notThisPersonAction'), icon: 'i-lucide-user-x', onSelect: () => startCorrect('remove', ids, clear) },
            { label: $t('lens.people.reassign'), icon: 'i-lucide-user-round-pen', onSelect: () => startCorrect('move', ids, clear) },
            { label: $t('lens.people.createPerson'), icon: 'i-lucide-user-plus', onSelect: () => startCorrect('new', ids, clear) },
          ], [
            { label: $t('lens.people.setCover'), icon: 'i-lucide-image', disabled: ids.length !== 1, onSelect: () => correct('cover', undefined, { ids, clear }) },
          ]]"
          :content="{ align: 'end' }"
        >
          <UButton icon="i-lucide-users" color="neutral" variant="ghost" :aria-label="$t('lens.people.correctMenu')"><span class="hidden lg:inline">{{ $t('lens.people.correctMenu') }}</span></UButton>
        </UDropdownMenu>
      </template>
      <template #header>
        <div v-if="person" class="mb-6 flex flex-col items-center gap-4 rounded-2xl bg-linear-to-b from-(--ui-bg-elevated)/70 to-transparent px-4 pt-6 pb-2 sm:flex-row sm:items-end sm:px-6">
          <button type="button" class="size-28 shrink-0 overflow-hidden rounded-full bg-(--ui-bg-elevated) shadow-lg ring-4 ring-(--ui-bg) sm:size-32" :aria-label="$t('lens.people.choosePicture')" @click="managing = true">
            <img v-if="person.thumb" :src="person.thumb" alt="" class="size-full object-cover">
          </button>
          <div class="min-w-0 flex-1 text-center sm:pb-2 sm:text-start">
            <input
              v-if="editing"
              id="person-name"
              v-model="draft"
              class="w-full max-w-md rounded-lg bg-(--ui-bg) px-3 py-1.5 text-2xl font-semibold text-(--ui-text-highlighted) outline-none ring-2 ring-(--ui-primary)"
              :aria-label="$t('lens.people.name')"
              maxlength="120"
              :placeholder="$t('lens.people.addName')"
              @keydown.enter="saveName"
              @keydown.esc="editing = false"
              @blur="saveName"
            >
            <button v-else type="button" class="group/name inline-flex max-w-full items-center gap-2 rounded-lg px-1 text-2xl font-semibold" :class="person.name ? 'text-(--ui-text-highlighted)' : 'text-(--ui-text-muted)'" @click="startEdit">
              <span class="truncate">{{ person.name || $t('lens.people.addName') }}</span>
              <UIcon name="i-lucide-pencil" class="size-4 shrink-0 opacity-0 transition-opacity group-hover/name:opacity-60" />
            </button>
            <p class="mt-1 px-1 text-sm text-(--ui-text-muted)">
              {{ $t('lens.count', { count: person.assets }) }} · {{ $t('lens.people.faceCount', { count: person.faces }) }}
              <UBadge v-if="person.hidden" color="neutral" variant="soft" size="sm" class="ms-1">{{ $t('lens.people.hiddenBadge') }}</UBadge>
            </p>
          </div>
        </div>
        <div v-if="review && review.state && (review.active || !review.seen) && review.state !== 'undone'" class="mb-6 rounded-xl border border-(--ui-border) bg-(--ui-bg-elevated)/60 px-4 py-3" role="status" aria-live="polite">
          <template v-if="review.active">
            <div class="flex flex-wrap items-baseline justify-between gap-x-4 gap-y-1">
              <p class="font-medium text-(--ui-text-highlighted)">{{ $t('lens.people.reviewTitle') }} · {{ reviewPercent }} %</p>
              <p class="text-sm text-(--ui-text-muted) tabular-nums">
                <template v-if="review.state === 'queued'">{{ $t('lens.people.reviewQueued') }}</template>
                <template v-else-if="review.state === 'computing'">{{ $t('lens.people.reviewComputing', { done: fmtNumber(review.done ?? 0), total: fmtNumber(review.total ?? 0), remaining: fmtNumber(Math.max(0, (review.total ?? 0) - (review.done ?? 0))) }) }}</template>
                <template v-else>{{ $t('lens.people.reviewApplying') }}</template>
              </p>
            </div>
            <UProgress class="mt-2" :model-value="reviewPercent" :max="100" size="sm" :aria-label="$t('lens.people.reviewTitle')" />
            <p class="mt-2 text-xs text-(--ui-text-muted)">{{ $t('lens.people.reviewLeave') }}</p>
          </template>
          <div v-else class="flex flex-wrap items-center gap-3">
            <UIcon :name="review.state === 'failed' ? 'i-lucide-circle-alert' : 'i-lucide-circle-check'" class="size-5 shrink-0" :class="review.state === 'failed' ? 'text-(--ui-error)' : 'text-(--ui-success)'" />
            <p class="me-auto min-w-0 text-sm">
              <template v-if="review.state === 'failed'">{{ $t('lens.people.reviewFailed') }}</template>
              <template v-else-if="review.result?.split">{{ $t('lens.people.reviewDoneDetail', { moved: review.result.moved, people: review.result.people, unassigned: review.result.unassigned }) }}</template>
              <template v-else>{{ $t('lens.people.reviewClean') }}</template>
            </p>
            <UButton v-if="review.undo" icon="i-lucide-undo-2" color="neutral" variant="outline" size="sm" :loading="working" @click="undoReview">{{ $t('lens.faces.undo') }}</UButton>
            <UButton v-if="review.state === 'failed'" icon="i-lucide-rotate-ccw" color="neutral" variant="outline" size="sm" @click="reviewGroup">{{ $t('common.retry') }}</UButton>
            <UButton icon="i-lucide-x" color="neutral" variant="ghost" size="sm" :aria-label="$t('common.close')" @click="dismissReview" />
          </div>
        </div>
      </template>
    </LensLibrary>
    <USlideover v-if="person" v-model:open="managing" :title="$t('lens.people.facesOf', { name: person.name || $t('lens.people.unnamed') })" :ui="{ content: 'max-w-2xl' }">
      <template #body>
        <LensFaceManager :person="person" @changed="onFacesChanged" @open="(a: string) => { managing = false; openAsset(a) }" />
      </template>
    </USlideover>
    <LensPersonPicker v-if="correctMode === 'move' && person && correcting" :title="$t('lens.people.reassignTitle', { count: correcting.ids.length })" :exclude="[person.id]" :allow-new="false" @close="correctMode = null" @pick="(target: { person?: string }) => correct('move', target)" />
    <UModal
      v-if="person"
      :open="correctMode === 'remove' || correctMode === 'new'"
      :title="correctMode === 'new' ? $t('lens.people.createPerson') : $t('lens.people.removeTitle', { count: correcting?.ids.length ?? 0, name: person.name || $t('lens.people.unnamed') })"
      :description="correctMode === 'new' ? $t('lens.people.createHint', { count: correcting?.ids.length ?? 0 }) : $t('lens.people.removeHint')"
      @update:open="(open: boolean) => { if (!open) correctMode = null }"
    >
      <template v-if="correctMode === 'new'" #body>
        <form id="new-person" @submit.prevent="newName.trim() && correct('new', { name: newName.trim() })">
          <UFormField :label="$t('lens.people.name')">
            <UInput v-model="newName" autofocus maxlength="120" class="w-full" :placeholder="$t('lens.people.addName')" />
          </UFormField>
        </form>
      </template>
      <template #footer>
        <div class="flex w-full justify-end gap-2">
          <UButton color="neutral" variant="ghost" @click="correctMode = null">{{ $t('common.cancel') }}</UButton>
          <UButton v-if="correctMode === 'new'" type="submit" form="new-person" icon="i-lucide-user-plus" :disabled="!newName.trim()" :loading="working">{{ $t('lens.people.createAction') }}</UButton>
          <UButton v-else icon="i-lucide-user-x" :loading="working" @click="correct('remove')">{{ $t('lens.people.notThisPersonAction') }}</UButton>
        </div>
      </template>
    </UModal>
    <LensPersonPicker v-if="merging && person" :title="$t('lens.people.mergeInto', { name: person.name || $t('lens.people.unnamed') })" :exclude="[person.id]" :allow-new="false" multiple @close="merging = false" @pick="mergeWith" />
    <LensViewer v-if="viewing && !unassigned" :asset="viewing" :list="[viewing]" view="timeline" :album-id="null" @close="viewing = null" @changed="lens.changed()" />
  </LensGate>
</template>
