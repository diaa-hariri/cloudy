<script setup lang="ts">
import { useIntervalFn } from '@vueuse/core'
import type { AdminOrganizer, OrganizerRun } from '~/utils/types'

// Photo Organiser (D-217): what an account's intelligent albums rest on, and the re-evaluation of what is already in the
// library. Nothing here starts by itself; counts only, never somebody's pictures or album names.
definePageMeta({ layout: 'app', middleware: 'admin' })
const { t } = useI18n()
useHead({ title: () => t('admin.nav.organizer') })
const api = useApi()
const f = useFormat()
const toast = useToast()
const errorText = useErrorText()
const account = ref<string>()
const { data, error, needsTwoFactor, reload, loading } = useAdminData(() => api.get<AdminOrganizer>('/admin/lens/organizer' + (account.value ? `?user=${encodeURIComponent(account.value)}` : '')))
watch(() => data.value?.user, (u) => u && (account.value ??= u))
const busy = ref(false)
useIntervalFn(() => document.visibilityState === 'visible' && !busy.value && reload(), 5000)

type Choice = 'all' | 'album' | 'photos' | 'videos' | 'unclassified' | 'uncertain'
const choice = ref<Choice>('all')
const kind = ref<'both' | 'photo' | 'video'>('both')
const album = ref<string>()
const recreate = ref(false)
const choices = computed(() => (['all', 'album', 'photos', 'videos', 'unclassified', 'uncertain'] as const).map((value) => ({ value, label: t(`admin.organizer.choices.${value}`), description: t(`admin.organizer.choices.${value}Hint`) })))
const albums = computed(() => (data.value?.albums ?? []).map((a) => ({ value: a.key, label: t(`admin.organizer.albums.${a.key}`), description: t(`admin.organizer.albumState.${a.state}`, { count: f.number(a.items) }) })))
const deleted = computed(() => (data.value?.albums ?? []).filter((a) => a.state === 'deleted' && (choice.value !== 'album' || a.key === album.value)).length)
const run = computed(() => data.value?.run)
const percent = (r: OrganizerRun) => (r.total ? Math.floor(((r.done + r.failed) / r.total) * 100) : 100)
const nameOf = (id: string) => data.value?.accounts.find((a) => a.id === id)?.name ?? id
const title = (r: OrganizerRun) => (r.scope === 'album' ? t('admin.organizer.runAlbum', { album: t(`admin.organizer.albums.${r.category}`) }) : r.scope === 'all' ? t(`admin.organizer.choices.${r.kind === 'photo' ? 'photos' : r.kind === 'video' ? 'videos' : 'all'}`) : t(`admin.organizer.choices.${r.scope}`))
const sum = (x?: Record<string, number>) => Object.values(x ?? {}).reduce((a, b) => a + b, 0)
const confirming = ref<'start' | 'cancel' | null>(null)
async function send(path: string, body?: unknown) {
  busy.value = true
  confirming.value = null
  try {
    data.value = await api.post<AdminOrganizer>('/admin/lens/organizer' + path, body)
  } catch (e) {
    toast.add({ title: errorText(e), color: 'error' })
    await reload()
  } finally {
    busy.value = false
  }
}
const start = () =>
  send('', {
    user: account.value,
    scope: choice.value === 'photos' || choice.value === 'videos' ? 'all' : choice.value,
    kind: choice.value === 'photos' ? 'photo' : choice.value === 'videos' ? 'video' : kind.value === 'both' || choice.value === 'all' ? null : kind.value,
    category: choice.value === 'album' ? album.value : null,
    recreate: recreate.value && deleted.value > 0,
  })
const levels = ['confirmed', 'high', 'probable', 'unknown'] as const
const others = ['tiktok', 'facebook', 'youtube', 'snapchat', 'social', 'camera', 'download'] as const
const card = 'rounded-xl bg-(--ui-bg) p-6 ring-1 ring-(--ui-border)'
const line = 'flex justify-between gap-4 py-2'
</script>

<template>
  <AdminFrame :error="error" :needs-two-factor="needsTwoFactor">
    <template #toolbar>
      <div class="min-w-0 flex-1">
        <h1>{{ $t('admin.nav.organizer') }}</h1>
        <p>{{ $t('admin.organizer.subtitle') }}</p>
      </div>
      <UButton color="neutral" variant="ghost" icon="i-lucide-refresh-cw" :loading="loading" :aria-label="$t('admin.refresh')" @click="reload" />
    </template>
    <div v-if="!data" class="space-y-4"><USkeleton class="h-32" /><USkeleton class="h-64" /></div>
    <p v-else-if="!data.accounts.length" :class="card" class="text-(--ui-text-muted)">{{ $t('admin.organizer.nobody') }}</p>
    <div v-else class="space-y-6">
      <section v-if="run" :class="card" data-testid="organizer-run">
        <div class="flex flex-wrap items-start gap-4">
          <div class="min-w-48 flex-1" role="status">
            <h2 class="font-semibold text-(--ui-text-highlighted)">{{ title(run) }}</h2>
            <p class="text-sm text-(--ui-text-muted)"><bdi>{{ nameOf(run.user) }}</bdi> · {{ run.state === 'paused' ? $t('admin.organizer.paused') : run.waiting ? $t(`admin.organizer.waiting.${run.waiting}`) : $t('admin.organizer.running') }}</p>
          </div>
          <UButton v-if="run.state === 'running'" icon="i-lucide-pause" color="neutral" variant="outline" :loading="busy" @click="send('/pause')">{{ $t('admin.organizer.pause') }}</UButton>
          <UButton v-else icon="i-lucide-play" :loading="busy" @click="send('/resume')">{{ $t('admin.organizer.resume') }}</UButton>
          <UButton icon="i-lucide-square" color="error" variant="soft" :disabled="busy" @click="confirming = 'cancel'">{{ $t('admin.organizer.cancel') }}</UButton>
        </div>
        <UProgress class="mt-4" :model-value="percent(run)" :aria-label="$t('admin.organizer.progress')" />
        <p class="mt-2 text-sm tabular-nums text-(--ui-text-muted)">{{ $t('admin.organizer.progressLine', { done: f.number(run.done), total: f.number(run.total), left: f.number(run.left), failed: f.number(run.failed) }) }}</p>
        <p class="mt-1 text-sm tabular-nums text-(--ui-text-muted)">{{ $t('admin.organizer.changes', { added: f.number(sum(run.changes.added)), removed: f.number(sum(run.changes.removed)) }) }}</p>
      </section>

      <section v-else :class="card">
        <h2 class="font-semibold text-(--ui-text-highlighted)">{{ $t('admin.organizer.title') }}</h2>
        <p class="mt-1 text-sm text-(--ui-text-muted)">{{ $t('admin.organizer.hint') }}</p>
        <div class="mt-5 grid gap-6 lg:grid-cols-2">
          <URadioGroup v-model="choice" :items="choices" :legend="$t('admin.organizer.what')" />
          <div class="flex flex-col gap-5">
            <UFormField :label="$t('admin.organizer.account')"><USelect v-model="account" :items="data.accounts.map((a) => ({ value: a.id, label: a.name }))" class="w-full" @update:model-value="reload" /></UFormField>
            <UFormField v-if="choice === 'album'" :label="$t('admin.organizer.album')"><USelect v-model="album" :items="albums" :placeholder="$t('admin.organizer.chooseAlbum')" class="w-full" /></UFormField>
            <UFormField v-if="choice === 'unclassified' || choice === 'uncertain'" :label="$t('admin.organizer.kind')"><USelect v-model="kind" :items="(['both', 'photo', 'video'] as const).map((value) => ({ value, label: $t(`admin.organizer.kinds.${value}`) }))" class="w-full" /></UFormField>
            <USwitch v-if="deleted" v-model="recreate" :label="$t('admin.organizer.recreate')" :description="$t('admin.organizer.recreateHint', { count: deleted }, deleted)" />
            <p class="flex items-start gap-1.5 text-[13px] text-(--ui-text-muted)"><UIcon name="i-lucide-shield-check" class="mt-0.5 size-3.5 shrink-0" />{{ $t('admin.organizer.safe') }}</p>
            <UButton class="self-start" size="lg" icon="i-lucide-play" :loading="busy" :disabled="choice === 'album' && !album" @click="confirming = 'start'">{{ $t('admin.organizer.start') }}</UButton>
          </div>
        </div>
      </section>

      <div class="grid gap-6 xl:grid-cols-2">
        <section v-if="data.videos" :class="card" data-testid="organizer-videos">
          <h2 class="font-semibold text-(--ui-text-highlighted)">{{ $t('admin.organizer.videos') }}</h2>
          <dl class="mt-3 divide-y divide-(--ui-border) text-sm">
            <div :class="line"><dt class="text-(--ui-text-muted)">{{ $t('admin.organizer.total') }}</dt><dd class="tabular-nums">{{ f.number(data.videos.total) }}</dd></div>
            <div :class="line"><dt class="text-(--ui-text-muted)">{{ $t('admin.organizer.evaluated') }}</dt><dd class="tabular-nums">{{ f.number(data.videos.evaluated) }}</dd></div>
            <div :class="line"><dt>{{ $t('lens.source.names.instagram') }}</dt><dd class="tabular-nums">{{ f.number(data.videos.origins.instagram ?? 0) }}</dd></div>
            <div :class="line"><dt>{{ $t('admin.organizer.throughWhatsapp') }}</dt><dd class="tabular-nums">{{ f.number(data.videos.whatsapp) }}</dd></div>
            <div v-for="o in others" :key="o" :class="line"><dt>{{ $t(`lens.source.names.${o}`) }}</dt><dd class="tabular-nums">{{ f.number(data.videos.origins[o] ?? 0) }}</dd></div>
            <div :class="line"><dt>{{ $t('admin.organizer.unknownSource') }}</dt><dd class="tabular-nums">{{ f.number(data.videos.unknown) }}</dd></div>
            <div :class="line"><dt class="text-(--ui-text-muted)">{{ $t('admin.organizer.answered') }}</dt><dd class="tabular-nums">{{ f.number(data.videos.answered) }}</dd></div>
            <div :class="line"><dt class="text-(--ui-text-muted)">{{ $t('admin.organizer.looking') }}</dt><dd class="tabular-nums">{{ f.number(data.videos.looking) }}</dd></div>
            <div :class="line"><dt class="text-(--ui-text-muted)">{{ $t('admin.organizer.unread') }}</dt><dd class="tabular-nums">{{ f.number(data.videos.unread) }}</dd></div>
          </dl>
        </section>
        <div class="space-y-6">
          <section v-for="k in (['videos', 'photos'] as const)" v-show="data[k]" :key="k" :class="card">
            <h2 class="font-semibold text-(--ui-text-highlighted)">{{ $t(k === 'videos' ? 'admin.organizer.sureVideos' : 'admin.organizer.surePhotos') }}</h2>
            <dl v-if="data[k]" class="mt-3 divide-y divide-(--ui-border) text-sm">
              <div v-if="k === 'photos'" :class="line"><dt class="text-(--ui-text-muted)">{{ $t('admin.organizer.total') }}</dt><dd class="tabular-nums">{{ f.number(data[k]!.total) }}</dd></div>
              <div v-if="k === 'photos'" :class="line"><dt class="text-(--ui-text-muted)">{{ $t('admin.organizer.evaluated') }}</dt><dd class="tabular-nums">{{ f.number(data[k]!.evaluated) }}</dd></div>
              <div v-for="l in levels" :key="l" :class="line"><dt>{{ $t(`lens.source.levels.${l}`) }}</dt><dd class="tabular-nums">{{ f.number(data[k]!.levels[l]) }}</dd></div>
              <div :class="line"><dt class="text-(--ui-text-muted)">{{ $t('admin.organizer.inNoAlbum') }}</dt><dd class="tabular-nums">{{ f.number(data[k]!.unclassified) }}</dd></div>
              <div :class="line"><dt class="text-(--ui-text-muted)">{{ $t('admin.organizer.last') }}</dt><dd>{{ data[k]!.last ? f.brief(data[k]!.last!) : $t('admin.organizer.never') }}</dd></div>
            </dl>
          </section>
          <section v-if="data.last" :class="card" data-testid="organizer-last">
            <h2 class="font-semibold text-(--ui-text-highlighted)">{{ $t('admin.organizer.lastRun') }}</h2>
            <p class="mt-2 text-sm">{{ title(data.last) }} · {{ $t(`admin.organizer.ended.${data.last.state}`) }}<template v-if="data.last.finished"> · {{ f.brief(data.last.finished) }}</template></p>
            <p class="mt-1 text-sm tabular-nums text-(--ui-text-muted)">{{ $t('admin.organizer.progressLine', { done: f.number(data.last.done), total: f.number(data.last.total), left: f.number(data.last.left), failed: f.number(data.last.failed) }) }}</p>
            <p class="mt-1 text-sm tabular-nums text-(--ui-text-muted)">{{ $t('admin.organizer.changes', { added: f.number(sum(data.last.changes.added)), removed: f.number(sum(data.last.changes.removed)) }) }}</p>
            <p v-if="data.last.changes.held" class="mt-1 text-sm text-(--ui-text-muted)">{{ $t('admin.organizer.held', { count: data.last.changes.held }, data.last.changes.held) }}</p>
          </section>
        </div>
      </div>
    </div>
    <UModal :open="!!confirming" :title="$t(confirming === 'cancel' ? 'admin.organizer.cancelTitle' : 'admin.organizer.startTitle')" :description="$t(confirming === 'cancel' ? 'admin.organizer.cancelBody' : 'admin.organizer.startBody')" @update:open="(v) => !v && (confirming = null)">
      <template #footer>
        <UButton v-if="confirming === 'cancel'" color="error" @click="send('/cancel')">{{ $t('admin.organizer.cancel') }}</UButton>
        <UButton v-else @click="start">{{ $t('admin.organizer.start') }}</UButton>
        <UButton color="neutral" variant="ghost" @click="confirming = null">{{ $t('admin.organizer.back') }}</UButton>
      </template>
    </UModal>
  </AdminFrame>
</template>
