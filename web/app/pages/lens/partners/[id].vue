<script setup lang="ts">
import type { LensPartner } from '~/utils/types'

// A library a partner shares with me (design 36, "Voir ses photos"): their timeline, read-only.
definePageMeta({ layout: 'app' })
const { t } = useI18n()
const route = useRoute()
const lens = useLens()
const id = computed(() => String(route.params.id))
const partner = ref<LensPartner | null>(null)
const missing = ref(false)
watch(
  id,
  async (v) => {
    partner.value = null
    missing.value = false
    partner.value = await lens.partner(v).catch(() => ((missing.value = true), null))
  },
  { immediate: true },
)
useHead({ title: () => `${partner.value ? t('lens.partners.photosOf', { name: partner.value.name }) : t('lens.partners.title')} · ${t('apps.lens.name')}` })
</script>

<template>
  <LensGate>
    <LensFrame v-if="missing">
      <div class="grid place-items-center py-24 text-center">
        <span class="grid size-16 place-items-center rounded-2xl bg-(--ui-bg-elevated)"><UIcon name="i-lucide-users-round" class="size-7 text-(--ui-text-muted)" /></span>
        <p class="mt-4 font-medium text-(--ui-text-highlighted)">{{ $t('lens.partners.gone') }}</p>
        <UButton class="mt-5" color="neutral" variant="outline" to="/lens/sharing">{{ $t('lens.partners.title') }}</UButton>
      </div>
    </LensFrame>
    <LensLibrary v-else-if="partner" :key="id" view="partner" :album-id="id" :title="$t('lens.partners.photosOf', { name: partner.name })">
      <template #actions>
        <UButton color="neutral" variant="ghost" icon="i-lucide-arrow-left" class="rtl:[&_svg]:rotate-180" to="/lens/sharing">{{ $t('lens.partners.title') }}</UButton>
      </template>
    </LensLibrary>
  </LensGate>
</template>
