<script setup lang="ts">
import { ApiProblem } from '~/utils/problem'

// What a share link shows, without an account: a file, a folder (browsable), a photo or an album.
definePageMeta({ layout: 'public', guest: true })
const route = useRoute()
const router = useRouter()
const links = useLinks()
const f = useFormat()
const { t } = useI18n()
const token = computed(() => String(route.params.token))

type Info = { target_type: string; title: string; owner_name: string; expires_at: string | null; allow_download: boolean }
type Entry = { id: string; name?: string; filename?: string; kind: string; size?: number | null; content_type?: string | null; thumb?: string | null; preview?: string | null; play?: string | null; doc?: string | null; doc_status?: string | null; live_play?: string | null; taken_at?: string; updated_at?: string }
type Content =
  | { kind: 'file' | 'asset'; item: Entry }
  | { kind: 'folder'; folder: { id: string; name: string }; breadcrumbs: { id: string; name: string }[]; items: Entry[]; total: number }
  | { kind: 'album'; title: string; total: number; items: Entry[]; next: string | null }

const state = ref<'loading' | 'password' | 'ready' | 'gone' | 'missing' | 'error'>('loading')
const info = ref<Info | null>(null)
const content = ref<Content | null>(null)
const password = ref('')
const wrong = ref('')
const busy = ref(false)
const viewing = ref<Entry | null>(null)
useHead({ title: () => (info.value ? `${info.value.title} · ${t('brand.name')}` : t('brand.name')), meta: [{ name: 'referrer', content: 'no-referrer' }] })

async function load() {
  try {
    info.value = (await links.open(token.value)) as unknown as Info
    content.value = await links.content<Content>(token.value, route.query.folder ? { folder: String(route.query.folder) } : {})
    state.value = 'ready'
  } catch (e) {
    const p = e instanceof ApiProblem ? e : null
    state.value = p?.status === 401 ? 'password' : p?.status === 410 ? 'gone' : p?.status === 404 ? 'missing' : 'error'
  }
}
onMounted(load)
watch(() => route.query.folder, () => state.value === 'ready' && load())

async function unlock() {
  busy.value = true
  wrong.value = ''
  try {
    await links.unlock(token.value, password.value)
    password.value = ''
    await load()
  } catch (e) {
    const p = e instanceof ApiProblem ? e : null
    wrong.value = p?.code === 'too_many_attempts' ? t('shareLinks.public.tooMany') : t('shareLinks.public.wrong')
  } finally {
    busy.value = false
  }
}
async function more() {
  const c = content.value
  if (!c || c.kind !== 'album' || !c.next) return
  const page = await links.content<Content>(token.value, { before: c.next })
  if (page.kind === 'album') content.value = { ...c, items: [...c.items, ...page.items], next: page.next }
}
// Everything shown (this folder with its subfolders, or the whole album) as one ZIP.
const zipping = ref(false)
const zipError = ref('')
async function downloadAll() {
  zipping.value = true
  zipError.value = ''
  try {
    startDownload((await links.archive(token.value, route.query.folder ? String(route.query.folder) : undefined)).url)
  } catch (e) {
    const p = e instanceof ApiProblem ? e : null
    zipError.value = p?.code === 'archive_empty' ? t('shareLinks.public.empty') : t('shareLinks.public.error')
  } finally {
    zipping.value = false
  }
}
function openEntry(e: Entry) {
  if (e.kind === 'folder') router.push({ query: { folder: e.id } })
  else viewing.value = e
}
const list = computed(() => (content.value && 'items' in content.value ? content.value.items : []))
function step(by: number) {
  const files = list.value.filter((e) => e.kind !== 'folder')
  const i = files.findIndex((e) => e.id === viewing.value?.id)
  const next = files[i + by]
  if (next) viewing.value = next
}
</script>

<template>
  <div>
    <div v-if="state === 'loading'" class="flex justify-center py-24" role="status"><UIcon name="i-lucide-loader-circle" class="size-6 animate-spin text-(--ui-text-muted)" /></div>

    <div v-else-if="state === 'password'" class="mx-auto mt-10 max-w-sm rounded-xl bg-(--ui-bg) p-6 ring-1 ring-(--ui-border)">
      <UIcon name="i-lucide-lock" class="size-6 text-(--ui-text-muted)" />
      <h1 class="mt-3 text-lg font-semibold text-(--ui-text-highlighted)">{{ $t('shareLinks.public.passwordTitle') }}</h1>
      <p class="mt-1 text-sm text-(--ui-text-muted)">{{ $t('shareLinks.public.passwordHint') }}</p>
      <form class="mt-5 space-y-3" @submit.prevent="unlock">
        <UFormField :label="$t('shareLinks.password')" :error="wrong || undefined">
          <UInput v-model="password" type="password" autocomplete="off" autofocus required class="w-full" />
        </UFormField>
        <UButton type="submit" block :loading="busy">{{ $t('shareLinks.public.open') }}</UButton>
      </form>
    </div>

    <div v-else-if="state !== 'ready'" class="mx-auto mt-16 max-w-md text-center">
      <UIcon :name="state === 'gone' ? 'i-lucide-link-2-off' : 'i-lucide-circle-help'" class="size-10 text-(--ui-text-dimmed)" />
      <h1 class="mt-4 text-lg font-semibold text-(--ui-text-highlighted)">{{ $t(`shareLinks.public.${state === 'gone' ? 'gone' : state === 'missing' ? 'missing' : 'error'}`) }}</h1>
      <p class="mt-1 text-sm text-(--ui-text-muted)">{{ $t('shareLinks.public.askOwner') }}</p>
    </div>

    <template v-else-if="info && content">
      <div class="mb-5 flex flex-wrap items-end gap-x-4 gap-y-1">
        <h1 class="me-auto text-2xl font-semibold text-(--ui-text-highlighted)">{{ content.kind === 'folder' ? content.folder.name : content.kind === 'album' ? content.title : info.title }}</h1>
        <p class="text-sm text-(--ui-text-muted)">
          {{ $t('shareLinks.public.sharedBy', { name: info.owner_name || '—' }) }}
          <template v-if="info.expires_at"> · {{ $t('shareLinks.until', { date: f.date(info.expires_at) }) }}</template>
          <template v-if="!info.allow_download"> · {{ $t('shareLinks.viewOnly') }}</template>
        </p>
        <UButton v-if="info.allow_download && (content.kind === 'folder' || content.kind === 'album') && list.length" size="sm" icon="i-lucide-download" :loading="zipping" @click="downloadAll">{{ $t('shareLinks.public.downloadAll') }}</UButton>
        <p v-if="zipError" class="w-full text-sm text-(--ui-error)" role="alert">{{ zipError }}</p>
      </div>

      <PublicItem v-if="content.kind === 'file' || content.kind === 'asset'" :item="content.item" :token="token" :allow-download="info.allow_download" />

      <template v-else>
        <nav v-if="content.kind === 'folder' && content.breadcrumbs.length > 1" class="mb-3 flex flex-wrap items-center gap-1 text-sm" :aria-label="$t('shareLinks.public.path')">
          <template v-for="(c, i) in content.breadcrumbs" :key="c.id">
            <UIcon v-if="i" name="i-lucide-chevron-right" class="size-4 text-(--ui-text-dimmed) rtl:rotate-180" />
            <NuxtLink :to="{ query: i ? { folder: c.id } : {} }" class="rounded px-1.5 py-0.5 hover:bg-(--ui-bg-elevated)" :aria-current="i === content.breadcrumbs.length - 1 ? 'page' : undefined">{{ c.name }}</NuxtLink>
          </template>
        </nav>
        <p v-if="!list.length" class="py-16 text-center text-sm text-(--ui-text-muted)">{{ $t('shareLinks.public.empty') }}</p>
        <ul v-else class="grid grid-cols-[repeat(auto-fill,minmax(9rem,1fr))] gap-3 sm:grid-cols-[repeat(auto-fill,minmax(11rem,1fr))]">
          <li v-for="e in list" :key="e.id">
            <button type="button" class="group block w-full rounded-xl text-start outline-none focus-visible:ring-2 focus-visible:ring-(--ui-primary)" @click="openEntry(e)">
              <span class="grid aspect-square place-items-center overflow-hidden rounded-xl bg-(--ui-bg-elevated)">
                <img v-if="e.thumb" :src="e.thumb" alt="" loading="lazy" class="size-full object-cover transition-transform group-hover:scale-[1.03]">
                <UIcon v-else :name="e.kind === 'folder' ? 'i-lucide-folder' : 'i-lucide-file'" class="size-10 text-(--ui-text-dimmed)" />
              </span>
              <span class="mt-1.5 block truncate text-sm">{{ e.name ?? e.filename }}</span>
            </button>
          </li>
        </ul>
        <div v-if="content.kind === 'album' && content.next" class="mt-6 flex justify-center"><UButton color="neutral" variant="outline" @click="more">{{ $t('lens.search.more') }}</UButton></div>
      </template>

      <UModal :open="!!viewing" fullscreen :title="viewing?.name ?? viewing?.filename ?? ''" @update:open="(v: boolean) => !v && (viewing = null)">
        <template #body>
          <div v-if="viewing" class="mx-auto max-w-6xl">
            <PublicItem :item="viewing" :token="token" :allow-download="info.allow_download" />
            <div class="mt-3 flex justify-between">
              <UButton icon="i-lucide-chevron-left" color="neutral" variant="ghost" class="rtl:rotate-180" :aria-label="$t('drive.preview.previous')" @click="step(-1)" />
              <UButton icon="i-lucide-chevron-right" color="neutral" variant="ghost" class="rtl:rotate-180" :aria-label="$t('drive.preview.next')" @click="step(1)" />
            </div>
          </div>
        </template>
      </UModal>
    </template>
  </div>
</template>
