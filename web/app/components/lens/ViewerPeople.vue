<script setup lang="ts">
import type { LensAssetFace } from '~/utils/types'

// People in the photo (details panel): faces with their names; hovering one outlines it on the photo.
// In edit mode each face can be given to someone (or a new person), taken off its person, or marked as
// not a face; a face the detector missed can be drawn on the photo (`draw`). Every change can be undone.
const props = defineProps<{ assetId: string; editable: boolean; canDraw?: boolean; revision?: number }>()
const emit = defineEmits<{ highlight: [box: [number, number, number, number] | null]; navigate: []; draw: []; undoable: [title: string, token: string, assetId: string] }>()
const lens = useLens()
const toast = useToast()
const errorText = useErrorText()
const { t } = useI18n()
const NuxtLinkComponent = resolveComponent('NuxtLink')

const faces = ref<LensAssetFace[] | null>(null)
const editing = ref(false)
const picking = ref<LensAssetFace | null>(null)
async function load() {
  const id = props.assetId
  faces.value = null
  const answer = await lens.assetFaces(id).catch(() => ({ faces: [] as LensAssetFace[] }))
  if (id === props.assetId) faces.value = answer.faces // not the faces of an item left meanwhile
}
watch(() => [props.assetId, props.revision], load, { immediate: true })

async function assign(face: LensAssetFace, target: { person?: string | null; name?: string | null }) {
  picking.value = null
  const id = props.assetId
  try {
    const answer = await lens.assignFaces([face.id], target)
    await load()
    lens.changed()
    emit('undoable', answer.person ? t('lens.people.moved', { count: 1, name: answer.person.name || t('lens.people.unnamed') }) : t('lens.people.removed', { count: 1 }), answer.undo, id)
  } catch (e) {
    toast.add({ title: errorText(e), color: 'error' })
  }
}
async function reject(face: LensAssetFace) {
  const id = props.assetId
  try {
    const answer = await lens.rejectFaces([face.id])
    await load()
    lens.changed()
    emit('undoable', t('lens.faces.rejected', { count: 1 }), answer.undo, id)
  } catch (e) {
    toast.add({ title: errorText(e), color: 'error' })
  }
}
async function rescan() {
  try {
    await lens.rescanFaces([props.assetId])
    toast.add({ title: t('lens.people.rescanQueued'), color: 'success' })
  } catch (e) {
    toast.add({ title: errorText(e), color: 'error' })
  }
}
const shown = computed(() => (faces.value ?? []).filter((f) => editing.value || !f.person?.hidden))
</script>

<template>
  <div v-if="faces && (faces.length || editable)" class="flex gap-3">
    <UIcon name="i-lucide-users-round" class="mt-0.5 size-4 shrink-0 text-(--ui-text-muted)" />
    <div class="min-w-0 flex-1">
      <dt class="flex items-center justify-between text-xs text-(--ui-text-muted)">
        {{ $t('lens.nav.people') }}
        <span v-if="editable" class="flex gap-1">
          <UButton v-if="editing" size="xs" color="neutral" variant="ghost" icon="i-lucide-scan-face" :aria-label="$t('lens.people.rescan')" @click="rescan" />
          <UButton v-if="canDraw" size="xs" color="neutral" variant="ghost" icon="i-lucide-user-round-plus" :aria-label="$t('lens.faces.add')" @click="emit('draw')" />
          <UButton v-if="faces.length" size="xs" color="neutral" variant="ghost" :icon="editing ? 'i-lucide-check' : 'i-lucide-pencil'" :aria-label="editing ? $t('common.done') : $t('lens.people.edit')" :aria-pressed="editing" @click="editing = !editing" />
        </span>
      </dt>
      <dd v-if="!faces.length" class="text-sm text-(--ui-text-muted)">{{ $t('lens.people.noneInPhoto') }}</dd>
      <dd v-else class="mt-1.5 flex flex-wrap gap-2">
        <div v-for="f in shown" :key="f.id" class="w-16 text-center" @mouseenter="emit('highlight', f.box)" @mouseleave="emit('highlight', null)" @focusin="emit('highlight', f.box)" @focusout="emit('highlight', null)">
          <component
            :is="!editing && f.person ? NuxtLinkComponent : 'button'"
            :to="!editing && f.person ? `/lens/people/${f.person.id}` : undefined"
            :type="editing || !f.person ? 'button' : undefined"
            class="relative mx-auto grid size-14 place-items-center overflow-hidden rounded-full bg-(--ui-bg-elevated) outline-none ring-offset-2 ring-offset-(--ui-bg) focus-visible:ring-2 focus-visible:ring-(--ui-primary)"
            :class="editing ? 'ring-2 ring-dashed ring-(--ui-border-accented)' : ''"
            :aria-label="f.person?.name || $t('lens.people.unknown')"
            @click="editing || !f.person ? (picking = f) : emit('navigate')"
          >
            <img v-if="f.thumb" :src="f.thumb" alt="" class="size-full object-cover">
            <UIcon v-else name="i-lucide-user-round" class="size-6 text-(--ui-text-dimmed)" />
          </component>
          <p class="mt-1 truncate text-xs" :class="f.person?.name ? 'text-(--ui-text-highlighted)' : 'text-(--ui-text-muted)'">{{ f.person ? f.person.name || $t('lens.people.unnamed') : $t('lens.people.unknown') }}</p>
          <button v-if="editing && f.person" type="button" class="block w-full text-[11px] text-(--ui-error) hover:underline" @click="assign(f, { person: null })">{{ $t('lens.people.remove') }}</button>
          <button v-if="editing" type="button" class="block w-full text-[11px] text-(--ui-text-muted) hover:underline" @click="reject(f)">{{ $t('lens.faces.notAFace') }}</button>
        </div>
      </dd>
    </div>
    <LensPersonPicker
      v-if="picking"
      :title="$t('lens.people.whoIsThis')"
      :exclude="picking.person ? [picking.person.id] : []"
      @close="picking = null"
      @pick="(target) => assign(picking!, target.person ? { person: target.person } : { name: target.name ?? null })"
    />
  </div>
</template>
