<script setup lang="ts">
import type { LensPerson } from '~/utils/types'

// One person: their photos and videos as a timeline (newest first, by month), with naming, favourite,
// hide, merge and face review. /lens/people/unassigned lists the faces nobody was recognised in.
definePageMeta({ layout: 'app' })
const route = useRoute()
const { t } = useI18n()
const lens = useLens()
const toast = useToast()
const errorText = useErrorText()

const id = computed(() => String(route.params.id))
const unassigned = computed(() => id.value === 'unassigned')
const person = ref<LensPerson | null>(null)
const failed = ref(false)
useHead({ title: () => `${unassigned.value ? t('lens.people.unassignedPage') : person.value?.name || t('lens.people.unnamed')} · Lens` })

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
async function save(body: { name?: string | null; hidden?: boolean; favorite?: boolean }) {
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
          v-if="person"
          :items="[[
            { label: $t('lens.people.rename'), icon: 'i-lucide-pencil', onSelect: startEdit },
            { label: $t('lens.people.mergeWith'), icon: 'i-lucide-merge', onSelect: () => (merging = true) },
            { label: person.hidden ? $t('lens.people.unhide') : $t('lens.people.hide'), icon: person.hidden ? 'i-lucide-eye' : 'i-lucide-eye-off', onSelect: () => save({ hidden: !person!.hidden }) },
          ]]"
          :content="{ align: 'end' }"
        >
          <UButton icon="i-lucide-ellipsis-vertical" color="neutral" variant="ghost" :aria-label="$t('lens.viewer.more')" />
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
      </template>
    </LensLibrary>
    <USlideover v-if="person" v-model:open="managing" :title="$t('lens.people.facesOf', { name: person.name || $t('lens.people.unnamed') })" :ui="{ content: 'max-w-2xl' }">
      <template #body>
        <LensFaceManager :person="person" @changed="onFacesChanged" @open="(a: string) => { managing = false; openAsset(a) }" />
      </template>
    </USlideover>
    <LensPersonPicker v-if="merging && person" :title="$t('lens.people.mergeInto', { name: person.name || $t('lens.people.unnamed') })" :exclude="[person.id]" :allow-new="false" multiple @close="merging = false" @pick="mergeWith" />
    <LensViewer v-if="viewing && !unassigned" :asset="viewing" :list="[viewing]" view="timeline" :album-id="null" @close="viewing = null" @changed="lens.changed()" />
  </LensGate>
</template>
