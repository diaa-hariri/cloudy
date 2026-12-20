<script setup lang="ts">
import type { LensPartner, LensPartners, Recipient, ShareLink } from '~/utils/types'

// Sharing (design 36): partners (libraries shared both ways, one direction per row) and the account's
// public links to Lens photos and albums, with their expiry, visits, download and password settings.
definePageMeta({ layout: 'app' })
const { t, locale } = useI18n()
useHead({ title: () => `${t('lens.partners.title')} · ${t('apps.lens.name')}` })
const lens = useLens()
const links = useLinks()
const f = useFormat()
const toast = useToast()
const errorText = useErrorText()

type LensLink = ShareLink & { thumb: string | null }
const partners = ref<LensPartners | null>(null)
const shared = ref<LensLink[] | null>(null)
const failed = ref(false)
async function load() {
  try {
    const [p, l] = await Promise.all([lens.partners(), lens.links()])
    partners.value = p
    shared.value = l.links
    failed.value = false
  } catch {
    failed.value = true
  }
}
const splash = useSplash()
onMounted(() => splash.hold(load()))

const rows = computed(() => [
  ...(partners.value?.shared_with_me.map((p) => ({ ...p, theirs: true })) ?? []),
  ...(partners.value?.shared_by_me.map((p) => ({ ...p, theirs: false })) ?? []),
])
const initials = (name: string) => name.split(/[\s@.]+/).filter(Boolean).map((w) => w[0]).slice(0, 2).join('').toUpperCase()

// Add partners: my library becomes visible to them, one-way (they do not share theirs back). The picker only
// selects; sharing happens on the explicit "Share my library" confirmation, which names everyone chosen.
const adding = ref(false)
const picked = ref<Recipient[]>([])
const addError = ref<string | null>(null)
const saving = ref(false)
const pickedNames = computed(() => new Intl.ListFormat(locale.value, { type: 'conjunction' }).format(picked.value.map((r) => r.name || r.email)))
watch(adding, (v) => {
  if (!v) {
    picked.value = []
    addError.value = null
  }
})
async function add() {
  if (!picked.value.length) return
  saving.value = true
  addError.value = null
  const failed: Recipient[] = []
  const done: string[] = []
  for (const r of picked.value) {
    try {
      partners.value = await lens.addPartner(r.email)
      done.push(r.name || r.email)
    } catch (e) {
      failed.push(r)
      addError.value = errorText(e, { recipient_not_found: t('lens.partners.notFound'), share_self: t('lens.partners.self') })
    }
  }
  if (done.length) toast.add({ title: t('lens.partners.added', { name: new Intl.ListFormat(locale.value, { type: 'conjunction' }).format(done) }), color: 'success' })
  picked.value = failed
  saving.value = false
  if (!failed.length) adding.value = false
}
const stopping = ref<(LensPartner & { theirs: boolean }) | null>(null)
async function stop() {
  const p = stopping.value
  if (!p) return
  try {
    partners.value = await lens.removePartner(p.id)
    toast.add({ title: p.theirs ? t('lens.partners.leftTheirs', { name: p.name }) : t('lens.partners.stoppedMine', { name: p.name }), color: 'success' })
  } catch (e) {
    toast.add({ title: errorText(e), color: 'error' })
  }
  stopping.value = null
}

// Links.
function expiry(l: ShareLink) {
  if (l.status === 'expired') return t('lens.partners.expired')
  if (!l.expires_at) return t('lens.partners.noExpiry')
  const days = Math.max(Math.ceil((new Date(l.expires_at.replace(' ', 'T')).getTime() - Date.now()) / 86400000), 0)
  return t('lens.partners.expiresIn', days)
}
async function copy(l: ShareLink) {
  if (!l.url) return
  try {
    await navigator.clipboard.writeText(links.absolute(l.url))
    toast.add({ title: t('shareLinks.copied'), color: 'success', icon: 'i-lucide-check' })
  } catch {
    toast.add({ title: t('common.unexpected'), color: 'error' })
  }
}
const revoking = ref<LensLink | null>(null)
async function revoke() {
  const l = revoking.value
  if (!l) return
  try {
    await links.revoke(l.id)
    shared.value = shared.value?.filter((x) => x.id !== l.id) ?? null
    toast.add({ title: t('lens.partners.linkOff'), color: 'success' })
  } catch (e) {
    toast.add({ title: errorText(e), color: 'error' })
  }
  revoking.value = null
}
const host = (url: string) => links.absolute(url).replace(/^https?:\/\//, '')
</script>

<template>
  <LensGate>
    <LensFrame>
      <template #toolbar>
        <div class="me-auto min-w-0">
          <h1>{{ $t('lens.partners.title') }}</h1>
          <p>{{ $t('lens.partners.subtitle') }}</p>
        </div>
      </template>

      <div v-if="failed && !partners" class="py-24 text-center">
        <p class="text-sm text-(--ui-text-muted)">{{ $t('common.unavailable') }}</p>
        <UButton class="mt-4" color="neutral" variant="outline" icon="i-lucide-rotate-ccw" @click="load">{{ $t('common.retry') }}</UButton>
      </div>
      <div v-else-if="!partners" class="flex justify-center py-24" role="status"><UIcon name="i-lucide-loader-circle" class="size-6 animate-spin text-(--ui-text-muted)" /><span class="sr-only">{{ $t('common.loading') }}</span></div>
      <template v-else>
        <!-- Partners -->
        <section aria-labelledby="partners-title">
          <div class="flex flex-wrap items-center gap-3">
            <h2 id="partners-title" class="me-auto text-lg font-semibold text-(--ui-text-highlighted)">{{ $t('lens.partners.partners') }} <span class="ms-1 text-sm font-normal text-(--ui-text-dimmed)">{{ f.number(rows.length) }}</span></h2>
            <UButton color="neutral" variant="outline" icon="i-lucide-plus" size="lg" class="rounded-control" @click="adding = true">{{ $t('lens.partners.add') }}</UButton>
          </div>
          <p class="mt-3 max-w-2xl text-[14.5px] leading-relaxed text-(--ui-text-muted)">{{ $t('lens.partners.intro') }}</p>
          <ul v-if="rows.length" class="mt-4 divide-y divide-(--ui-border) overflow-hidden rounded-2xl border border-(--ui-border) bg-(--ui-bg)">
            <li v-for="p in rows" :key="p.id + p.theirs" class="flex flex-wrap items-center gap-x-4 gap-y-3 px-[18px] py-4">
              <span class="grid size-11 shrink-0 place-items-center rounded-full bg-linear-to-br from-amber-400 to-orange-500 text-sm font-semibold text-white" aria-hidden="true">{{ initials(p.name) }}</span>
              <div class="min-w-0 flex-1">
                <p class="truncate font-semibold text-(--ui-text-highlighted)">{{ p.theirs ? $t('lens.partners.sharesWithYou', { name: p.name }) : $t('lens.partners.youShare', { name: p.name }) }}</p>
                <p class="truncate text-sm text-(--ui-text-muted)">{{ $t('lens.partners.since', { date: f.monthYear(p.since) }) }}</p>
              </div>
              <UButton v-if="p.theirs" color="neutral" variant="outline" size="lg" class="rounded-control" :to="`/lens/partners/${p.id}`">{{ $t('lens.partners.view') }}</UButton>
              <UButton color="error" variant="ghost" size="lg" @click="stopping = p">{{ $t('lens.partners.stop') }}</UButton>
            </li>
          </ul>
          <p v-else class="mt-4 rounded-2xl border border-dashed border-(--ui-border) px-5 py-6 text-center text-sm text-(--ui-text-muted)">{{ $t('lens.partners.none') }}</p>
        </section>

        <!-- Shared links -->
        <section class="mt-10" aria-labelledby="links-title">
          <h2 id="links-title" class="text-lg font-semibold text-(--ui-text-highlighted)">{{ $t('lens.partners.links') }} <span class="ms-1 text-sm font-normal text-(--ui-text-dimmed)">{{ f.number(shared?.length ?? 0) }}</span></h2>
          <ul v-if="shared?.length" class="mt-4 divide-y divide-(--ui-border) overflow-hidden rounded-2xl border border-(--ui-border) bg-(--ui-bg)">
            <li v-for="l in shared" :key="l.id" class="flex flex-wrap items-center gap-x-4 gap-y-3 px-[18px] py-4">
              <span class="size-14 shrink-0 overflow-hidden rounded-xl bg-(--ui-bg-elevated)">
                <img v-if="l.thumb" :src="l.thumb" alt="" class="size-full object-cover" loading="lazy" decoding="async">
                <UIcon v-else :name="l.target_type === 'lens_album' ? 'i-lucide-book-image' : 'i-lucide-image'" class="m-4 size-6 text-(--ui-text-dimmed)" />
              </span>
              <div class="min-w-0 flex-1">
                <p class="truncate font-semibold text-(--ui-text-highlighted)">{{ l.title }}</p>
                <p v-if="l.url" class="truncate font-mono text-[13px] text-(--ui-text-muted)" dir="ltr">{{ host(l.url) }}</p>
                <div class="mt-1.5 flex flex-wrap gap-1.5 text-xs font-medium">
                  <span class="rounded-md bg-(--ui-bg-elevated) px-2 py-0.5" :class="l.status === 'expired' ? 'text-(--ui-error)' : 'text-(--ui-text-toned)'">{{ expiry(l) }}</span>
                  <span class="rounded-md bg-(--ui-bg-elevated) px-2 py-0.5 text-(--ui-text-toned)">{{ $t('lens.partners.visits', l.visits) }}</span>
                  <span v-if="l.allow_download" class="rounded-md bg-(--ui-bg-elevated) px-2 py-0.5 text-(--ui-text-toned)">{{ $t('lens.partners.downloadAllowed') }}</span>
                  <span v-if="l.password" class="rounded-md bg-(--ui-bg-elevated) px-2 py-0.5 text-(--ui-text-toned)">{{ $t('lens.partners.passwordSet') }}</span>
                </div>
              </div>
              <UButton v-if="l.url && l.status === 'active'" color="neutral" variant="outline" size="lg" class="rounded-control" @click="copy(l)">{{ $t('lens.partners.copy') }}</UButton>
              <UButton color="error" variant="ghost" size="lg" @click="revoking = l">{{ $t('lens.partners.deactivate') }}</UButton>
            </li>
          </ul>
          <p v-else class="mt-4 rounded-2xl border border-dashed border-(--ui-border) px-5 py-6 text-center text-sm text-(--ui-text-muted)">{{ $t('lens.partners.noLinks') }}</p>
        </section>
      </template>

      <UModal v-model:open="adding" :title="$t('lens.partners.addTitle')" :description="$t('lens.partners.addBody')">
        <template #body>
          <form id="partner-form" class="flex flex-col gap-3" @submit.prevent="add">
            <CollabRecipientPicker v-model="picked" app="lens" :exclude="partners?.shared_by_me.map((p) => p.email) ?? []" :disabled="saving" />
            <p v-if="picked.length" class="flex gap-2 rounded-xl bg-(--ui-bg-elevated) p-3 text-sm text-(--ui-text-toned)" data-testid="partner-confirm">
              <UIcon name="i-lucide-shield-check" class="mt-0.5 size-4 shrink-0" />
              <span>{{ $t('lens.partners.confirm', { names: pickedNames }, picked.length) }}</span>
            </p>
            <p v-if="addError" class="text-sm text-(--ui-error)" role="alert">{{ addError }}</p>
          </form>
        </template>
        <template #footer>
          <div class="flex w-full justify-end gap-2">
            <UButton color="neutral" variant="ghost" @click="adding = false">{{ $t('common.cancel') }}</UButton>
            <UButton type="submit" form="partner-form" :loading="saving" :disabled="!picked.length" data-testid="partner-share">{{ $t('lens.partners.share') }}</UButton>
          </div>
        </template>
      </UModal>
      <UModal :open="!!stopping" :title="stopping?.theirs ? $t('lens.partners.leaveTitle', { name: stopping?.name }) : $t('lens.partners.stopTitle', { name: stopping?.name })" :description="stopping?.theirs ? $t('lens.partners.leaveBody') : $t('lens.partners.stopBody')" @update:open="(v: boolean) => !v && (stopping = null)">
        <template #footer>
          <div class="flex w-full justify-end gap-2">
            <UButton color="neutral" variant="ghost" @click="stopping = null">{{ $t('common.cancel') }}</UButton>
            <UButton color="error" @click="stop">{{ $t('lens.partners.stop') }}</UButton>
          </div>
        </template>
      </UModal>
      <UModal :open="!!revoking" :title="$t('lens.partners.deactivateTitle')" :description="$t('lens.partners.deactivateBody', { name: revoking?.title })" @update:open="(v: boolean) => !v && (revoking = null)">
        <template #footer>
          <div class="flex w-full justify-end gap-2">
            <UButton color="neutral" variant="ghost" @click="revoking = null">{{ $t('common.cancel') }}</UButton>
            <UButton color="error" @click="revoke">{{ $t('lens.partners.deactivate') }}</UButton>
          </div>
        </template>
      </UModal>
    </LensFrame>
  </LensGate>
</template>
