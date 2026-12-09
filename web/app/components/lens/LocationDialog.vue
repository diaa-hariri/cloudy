<script setup lang="ts">
import type { GeoPlace } from '~/utils/types'

// Set where photos were taken (search a place or click the map; the pin can be dragged). Only Cloudy's
// record changes: the files keep their own metadata.
const props = defineProps<{ ids: string[]; start?: { latitude: number; longitude: number } | null }>()
const emit = defineEmits<{ close: []; saved: [] }>()
const lens = useLens()
const toast = useToast()
const errorText = useErrorText()
const placeName = usePlaceName()
const { t } = useI18n()

const pick = ref<{ latitude: number; longitude: number } | null>(props.start ?? null)
const place = ref<GeoPlace | null>(null)
const q = ref('')
const results = ref<GeoPlace[]>([])
const saving = ref(false)
let timer: ReturnType<typeof setTimeout> | undefined
watch(q, (v) => {
  clearTimeout(timer)
  if (v.trim().length < 2) return void (results.value = [])
  timer = setTimeout(async () => {
    results.value = (await lens.searchPlaces(v.trim()).catch(() => ({ places: [] }))).places
  }, 180)
})
const mapRef = ref<{ flyTo: (lat: number, lon: number, zoom?: number) => void } | null>(null)
function choose(p: GeoPlace) {
  place.value = p
  pick.value = { latitude: p.latitude, longitude: p.longitude }
  results.value = []
  q.value = ''
  mapRef.value?.flyTo(p.latitude, p.longitude, 12)
}
function onPicked(latitude: number, longitude: number) {
  place.value = null // a spot of its own: the server names the nearest place
  pick.value = { latitude, longitude }
}
async function save() {
  if (!pick.value) return
  saving.value = true
  try {
    await lens.setLocation(props.ids, place.value ? { mode: 'set', place: place.value.id, latitude: pick.value.latitude, longitude: pick.value.longitude } : { mode: 'set', ...pick.value })
    toast.add({ title: t('lens.location.saved', { count: props.ids.length }), color: 'success' })
    emit('saved')
  } catch (e) {
    toast.add({ title: errorText(e), color: 'error' })
  } finally {
    saving.value = false
  }
}
</script>

<template>
  <UModal :open="true" :title="$t('lens.location.title', { count: ids.length })" :description="$t('lens.location.hint')" :ui="{ content: 'max-w-3xl' }" @update:open="(v: boolean) => !v && emit('close')">
    <template #body>
      <div class="relative">
        <UInput v-model="q" icon="i-lucide-search" class="w-full" :placeholder="$t('lens.places.searchPlaceholder')" :aria-label="$t('lens.places.search')" autofocus />
        <ul v-if="results.length" class="absolute inset-x-0 top-full z-20 mt-1 max-h-64 overflow-y-auto rounded-lg bg-(--ui-bg) p-1 shadow-xl ring-1 ring-(--ui-border)">
          <li v-for="p in results" :key="p.id">
            <button type="button" class="flex w-full items-center gap-2 rounded-md px-2.5 py-2 text-start text-sm hover:bg-(--ui-bg-elevated)" @click="choose(p)">
              <UIcon name="i-lucide-map-pin" class="size-4 shrink-0 text-(--ui-text-muted)" />
              <span class="truncate">{{ placeName({ name: p.name, region: p.region || null, country: p.country }) }}</span>
            </button>
          </li>
        </ul>
      </div>
      <div class="mt-3 h-[22rem] overflow-hidden rounded-xl ring-1 ring-(--ui-border)">
        <LensMap ref="mapRef" mode="pick" :pick="pick" @picked="onPicked" />
      </div>
      <p class="mt-2 text-xs tabular-nums text-(--ui-text-muted)">
        <template v-if="pick">{{ place ? placeName({ name: place.name, region: place.region || null, country: place.country }) + ' · ' : '' }}{{ pick.latitude.toFixed(5) }}, {{ pick.longitude.toFixed(5) }}</template>
        <template v-else>{{ $t('lens.location.clickMap') }}</template>
      </p>
    </template>
    <template #footer>
      <div class="flex w-full justify-end gap-2">
        <UButton color="neutral" variant="ghost" @click="emit('close')">{{ $t('common.cancel') }}</UButton>
        <UButton icon="i-lucide-map-pin-check" :disabled="!pick" :loading="saving" @click="save">{{ $t('lens.location.save') }}</UButton>
      </div>
    </template>
  </UModal>
</template>
