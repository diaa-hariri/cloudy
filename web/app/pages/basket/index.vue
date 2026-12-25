<script setup lang="ts">
import { useEventListener } from '@vueuse/core'
import type { BasketDetail, BasketItem, BasketItemOrTombstone, BasketList, NavItem, Translatable } from '~/utils/types'
import { parseItems } from '~/utils/quickentry'

// Basket (D-190, design 09 "Basket sur ordinateur" and 06 iPhone): lists on the left, the open list in the middle
// with the quick entry ("café, 2 kg pommes"), the basket (purchased items) on the right. Every change carries
// an id chosen here, so a retry after a network error never adds twice and Undo restores by the same id.
// Other members' changes arrive by the socket (basket_changed) as changes since the last known number.
definePageMeta({ layout: 'app' })
const { t } = useI18n()
const { say } = useWords()
const api = useApi()
const toast = useToast()
const errorText = useErrorText()
const route = useRoute()
const router = useRouter()
const f = useFormat()
const { session } = useSession()
useHead({ title: () => t('apps.basket.name') })

const lists = ref<BasketList[] | null>(null)
const list = ref<BasketList | null>(null)
const items = ref<BasketItem[]>([])
const seq = ref(0)
const loading = ref(false)
const currentId = computed(() => (route.query.list as string) || lists.value?.[0]?.id || null)
const canEdit = computed(() => list.value?.role === 'owner' || list.value?.role === 'editor')

async function loadLists() {
  try {
    lists.value = (await api.get<{ lists: BasketList[] }>('/basket/lists')).lists
  } catch (e) {
    lists.value ??= []
    toast.add({ title: errorText(e), color: 'error' })
  }
}
// Items with an unconfirmed change keep their local state when the list is reloaded.
function merge(detail: BasketDetail) {
  const local = new Map(items.value.filter((i) => i.state).map((i) => [i.id, i]))
  if (detail.full) {
    const fresh = detail.items.filter((i): i is BasketItem => !i.deleted)
    items.value = [...fresh.map((i) => local.get(i.id) ?? i), ...[...local.values()].filter((l) => !fresh.some((i) => i.id === l.id))]
  } else {
    const byId = new Map(items.value.map((i) => [i.id, i]))
    for (const i of detail.items as BasketItemOrTombstone[]) {
      if (local.has(i.id)) continue
      if (i.deleted) byId.delete(i.id)
      else byId.set(i.id, i)
    }
    items.value = [...byId.values()]
  }
  list.value = detail.list
  seq.value = detail.seq
  const at = lists.value?.findIndex((l) => l.id === detail.list.id) ?? -1
  if (at >= 0) lists.value![at] = detail.list
}
async function loadList(full = true) {
  const id = currentId.value
  if (!id) {
    list.value = null
    items.value = []
    return
  }
  loading.value = full && list.value?.id !== id
  try {
    const q = !full && list.value?.id === id && seq.value ? `?since=${seq.value}` : ''
    const detail = await api.get<BasketDetail>(`/basket/lists/${id}${q}`)
    // Two changes close together: the older answer can arrive last, or after another list was opened.
    if (id === currentId.value && !(list.value?.id === id && detail.seq < seq.value)) merge(detail)
  } catch (e) {
    if ((e as { status?: number }).status === 404) {
      list.value = null
      await loadLists()
      if (route.query.list) router.replace({ query: {} })
    } else toast.add({ title: errorText(e), color: 'error' })
  } finally {
    loading.value = false
  }
}
onMounted(async () => {
  await loadLists()
  await loadList()
})
watch(currentId, (id, old) => {
  if (id !== old) {
    items.value = []
    seq.value = 0
    loadList()
  }
})
useAppEvent('basket_changed', (d) => {
  if (d.list === currentId.value && !d.deleted && !d.removed) loadList(false)
  else if (d.list === currentId.value) loadList()
  loadLists()
})
useCatchUp(() => {
  loadList(false)
  loadLists()
})
// Back online: send what failed again (same ids, so nothing is added twice).
useEventListener(globalThis.window, 'online', () => {
  for (const i of items.value) if (i.state === 'failed') retry(i)
  loadList(false)
})

const remaining = computed(() =>
  items.value.filter((i) => !i.purchased).sort((a, b) => b.created_at.localeCompare(a.created_at)),
)
const purchased = computed(() =>
  items.value.filter((i) => i.purchased).sort((a, b) => (b.purchased_at || '').localeCompare(a.purchased_at || '')),
)
const others = computed(() => [list.value?.owner, ...(list.value?.members || [])].filter((p) => p && p.id !== session.value?.user.id))
const subtitle = computed(() => {
  if (!list.value) return ''
  const left = t('basket.toBuy', { count: remaining.value.length }, remaining.value.length)
  return others.value.length ? t('basket.with', { names: f.list(others.value.map((p) => p!.name.split(' ')[0]!)), left }) : left
})
const shopper = computed(() => {
  const s = list.value?.shopping
  return s?.person && s.person.id !== session.value?.user.id ? s.person : null
})
const shoppingMe = computed(() => list.value?.shopping?.person?.id === session.value?.user.id)

// --- quick entry ---------------------------------------------------------------------------------------------
const entry = ref('')
const entryInput = ref<{ inputRef?: HTMLInputElement } | null>(null)
const preview = computed(() => parseItems(entry.value))
const shake = ref(false)
const suggestions = ref<(Translatable & { name: string })[]>([])
async function loadSuggestions() {
  if (!currentId.value || !canEdit.value) return
  suggestions.value = (await api.get<{ suggestions: (Translatable & { name: string })[] }>(`/basket/lists/${currentId.value}/suggestions`).catch(() => ({ suggestions: [] }))).suggestions
    .slice(0, 6)
}
watch(() => list.value?.id, loadSuggestions)
const unitLabel = (u: string | null) => (u ? t(`basket.units.${u}`) : '')
const qty = (i: { quantity: number | null; unit: string | null }) =>
  i.quantity === null ? '' : i.unit ? `${f.number(i.quantity)} ${unitLabel(i.unit)}` : `× ${f.number(i.quantity)}`

async function send(parsed: { name: string; quantity: number | null; unit: string | null }[], allowDuplicates = false, ids?: string[]) {
  const id = list.value!.id
  const rows = parsed.map((p, n) => ({ id: ids?.[n] ?? newId(), name: p.name, quantity: p.quantity, unit: p.unit }))
  const retried = !!ids // items that failed before (offline) and are sent again
  const now = new Date().toISOString()
  const me = session.value ? { id: session.value.user.id, name: session.value.user.full_name, initials: '' } : null
  for (const r of rows) {
    const existing = items.value.find((i) => i.id === r.id)
    if (existing) existing.state = 'pending'
    else items.value.push({ ...r, unit: r.unit as BasketItem['unit'], note: null, purchased: false, purchased_by: null, purchased_at: null, added_by: me, created_at: now, updated_at: now, seq: 0, deleted: false, state: 'pending' })
  }
  try {
    const res = await api.post<{ items: BasketItem[]; duplicates: { id: string; existing: string; name: string }[]; list: BasketList; seq: number }>(
      `/basket/lists/${id}/items`, { items: rows, allow_duplicates: allowDuplicates },
    )
    const got = new Map(res.items.map((i) => [i.id, i]))
    items.value = items.value.flatMap((i) => (got.has(i.id) ? [got.get(i.id)!] : res.duplicates.some((d) => d.id === i.id) ? [] : [i]))
    list.value = res.list
    if (res.duplicates.length) {
      const dup = res.duplicates
      toast.add({
        title: t('basket.already', { names: f.list(dup.map((d) => d.name)) }, dup.length),
        icon: 'i-lucide-copy',
        actions: [{ label: t('basket.addAnyway'), onClick: () => send(dup.map((d) => ({ name: d.name, quantity: null, unit: null })), true) }],
      })
    }
    loadLists()
  } catch (e) {
    const offline = (e as { status?: number }).status === 0
    // A retry the server refuses (app off, share revoked, read-only) will not succeed later: say which items were
    // not saved and why, then drop them; the list reloads with the server's state.
    if (!offline && retried) {
      const names = rows.map((r) => items.value.find((x) => x.id === r.id)?.name).filter((n): n is string => !!n)
      items.value = items.value.filter((x) => !rows.some((r) => r.id === x.id))
      const refused = { read_only: t('collab.refused.readOnly'), not_found: t('collab.refused.gone'), app_disabled: t('collab.refused.noAccess'), app_access_denied: t('collab.refused.noAccess') }
      toast.add({ title: t('basket.notSaved', { names: f.list(names), reason: errorText(e, refused) }), color: 'error', icon: 'i-lucide-cloud-off' })
      return
    }
    for (const r of rows) {
      const i = items.value.find((x) => x.id === r.id)
      if (i) i.state = 'failed'
    }
    if (!offline) toast.add({ title: errorText(e), color: 'error' })
  }
}
function submit() {
  const parsed = preview.value
  if (!parsed.length || !list.value) {
    shake.value = true
    setTimeout(() => (shake.value = false), 400)
    return
  }
  entry.value = ''
  send(parsed)
}
function retry(i: BasketItem) {
  send([{ name: i.name, quantity: i.quantity, unit: i.unit }], false, [i.id])
}

// --- item changes ----------------------------------------------------------------------------------------------
async function setPurchased(i: BasketItem, value: boolean) {
  const before = { purchased: i.purchased, purchased_at: i.purchased_at }
  i.purchased = value
  i.purchased_at = value ? new Date().toISOString() : null
  try {
    Object.assign(i, await api.patch<BasketItem>(`/basket/items/${i.id}`, { purchased: value }), { state: undefined })
    loadLists()
  } catch (e) {
    Object.assign(i, before)
    toast.add({ title: errorText(e), color: 'error' })
  }
}
async function remove(i: BasketItem) {
  items.value = items.value.filter((x) => x.id !== i.id)
  try {
    await api.del(`/basket/items/${i.id}`)
    toast.add({
      title: t('basket.removedItem', { name: say(i, 'name') }),
      icon: 'i-lucide-trash-2',
      actions: [{ label: t('common.undo'), onClick: () => send([{ name: i.name, quantity: i.quantity, unit: i.unit }], true, [i.id]) }],
    })
    loadLists()
  } catch (e) {
    items.value.push(i)
    toast.add({ title: errorText(e), color: 'error' })
  }
}
async function clearPurchased() {
  const gone = purchased.value
  items.value = items.value.filter((i) => !i.purchased)
  try {
    await api.post(`/basket/lists/${list.value!.id}/clear-purchased`)
    loadLists()
  } catch (e) {
    items.value.push(...gone)
    toast.add({ title: errorText(e), color: 'error' })
  }
}
const shoppingBusy = ref(false)
async function toggleShopping() {
  shoppingBusy.value = true
  try {
    await api.put(`/basket/lists/${list.value!.id}/shopping`, { active: !shoppingMe.value })
    await loadList()
  } catch (e) {
    toast.add({ title: errorText(e), color: 'error' })
  } finally {
    shoppingBusy.value = false
  }
}

// --- lists ---------------------------------------------------------------------------------------------------
const naming = ref<'new' | 'rename' | null>(null)
const listName = ref('')
const nameText = useWording(() => (naming.value === 'rename' ? list.value : null), 'name', listName)
function openNaming(mode: 'new' | 'rename', name = '') {
  naming.value = mode
  nameText.fill()
  if (mode === 'new') listName.value = name
}
const namingOpen = computed({ get: () => !!naming.value, set: (v) => !v && (naming.value = null) })
async function saveName() {
  if (!listName.value.trim()) return
  try {
    if (naming.value === 'new') {
      const created = await api.post<BasketList>('/basket/lists', { id: newId(), name: listName.value.trim() })
      await loadLists()
      router.push({ query: { list: created.id } })
    } else {
      if (nameText.touched) await api.patch(`/basket/lists/${list.value!.id}`, { name: nameText.written() })
      await loadList()
      await loadLists()
    }
    naming.value = null
  } catch (e) {
    toast.add({ title: errorText(e), color: 'error' })
  }
}
const deleting = ref(false)
async function deleteList() {
  try {
    await api.del(`/basket/lists/${list.value!.id}`)
    deleting.value = false
    list.value = null
    await loadLists()
    router.replace({ query: {} })
  } catch (e) {
    toast.add({ title: errorText(e), color: 'error' })
  }
}
const sharing = ref(false)
async function afterLeave() {
  list.value = null
  await loadLists()
  router.replace({ query: {} })
}

const nav = computed<NavItem[]>(() => [
  ...(lists.value || []).map((l, n) => ({
    label: say(l, 'name'),
    icon: l.members.length || l.role !== 'owner' ? 'i-lucide-users' : 'i-lucide-list',
    to: `/basket?list=${l.id}`,
    current: l.id === currentId.value,
    badge: l.remaining ? f.number(l.remaining) : undefined,
    section: n === 0 ? t('basket.lists') : undefined,
  })),
])
const menu = computed(() => [
  [
    ...(list.value?.role === 'owner' ? [{ label: t('basket.rename'), icon: 'i-lucide-pencil', onSelect: (): void => { openNaming('rename') } }] : []),
    { label: t('basket.newList'), icon: 'i-lucide-plus', onSelect: (): void => { openNaming('new') } },
  ],
  list.value?.role === 'owner'
    ? [{ label: t('basket.deleteList'), icon: 'i-lucide-trash-2', color: 'error' as const, onSelect: (): void => { deleting.value = true } }]
    : [{ label: t('collab.leave'), icon: 'i-lucide-log-out', onSelect: (): void => { sharing.value = true } }],
])
</script>

<template>
  <AppGate app="basket">
    <AppFrame :title="$t('apps.basket.name')" :items="nav">
      <template #sidebar>
        <button type="button" class="flex min-h-11 items-center gap-3 rounded-control px-3.5 text-[15px] text-(--ui-text-muted) hover:bg-(--ui-bg-elevated)" @click="openNaming('new')">
          <UIcon name="i-lucide-plus" class="size-5" />{{ $t('basket.newList') }}
        </button>
      </template>
      <template v-if="list" #actions>
        <div v-if="others.length" class="flex -space-x-1.5 rtl:space-x-reverse" :aria-label="$t('collab.peopleWithAccess')">
          <CollabAvatar v-for="p in others" :key="p!.id" :person="p" />
        </div>
        <UButton icon="i-lucide-user-plus" color="neutral" variant="outline" @click="sharing = true">{{ $t('collab.share') }}</UButton>
        <UButton :loading="shoppingBusy" :variant="shoppingMe ? 'soft' : 'solid'" color="neutral" @click="toggleShopping">
          {{ shoppingMe ? $t('basket.stopShopping') : $t('basket.startShopping') }}
        </UButton>
      </template>
      <template #toolbar>
        <div v-if="list" class="min-w-0 flex-1">
          <h1 class="truncate"><bdi>{{ say(list, 'name') }}</bdi></h1>
          <p>{{ subtitle }}</p>
          <Translation app="basket" kind="list" :row="list" field="name" :can-edit="canEdit" />
        </div>
        <h1 v-else-if="lists && !lists.length">{{ $t('apps.basket.name') }}</h1>
        <UDropdownMenu v-if="list" :items="menu">
          <UButton icon="i-lucide-ellipsis" color="neutral" variant="ghost" :aria-label="$t('basket.listActions')" />
        </UDropdownMenu>
      </template>

      <!-- Lists as chips on phones (design 06): the sidebar is in the menu there. -->
      <nav v-if="lists && lists.length > 1" class="-mx-(--page-gutter) mb-4 flex gap-2 overflow-x-auto px-(--page-gutter) lg:hidden" :aria-label="$t('basket.lists')">
        <NuxtLink
          v-for="l in lists"
          :key="l.id"
          :to="`/basket?list=${l.id}`"
          class="flex h-9 shrink-0 items-center gap-1.5 rounded-full px-3.5 text-sm font-medium"
          :class="l.id === currentId ? 'bg-(--ui-primary) text-(--ui-text-inverted)' : 'bg-(--ui-bg-elevated) text-(--ui-text)'"
          :aria-current="l.id === currentId ? 'page' : undefined"
        >{{ say(l, 'name') }}<span v-if="l.remaining" class="tabular-nums opacity-70">{{ f.number(l.remaining) }}</span></NuxtLink>
      </nav>

      <div v-if="!lists || loading" class="flex max-w-2xl flex-col gap-2" role="status" :aria-label="$t('common.loading')">
        <div v-for="n in 5" :key="n" class="sk h-14 rounded-2xl bg-(--ui-bg-elevated)" />
      </div>

      <!-- No list yet (design: a simple sentence and examples). -->
      <AppEmptyState v-else-if="!list" app="basket" :title="$t('basket.emptyTitle')" :body="$t('basket.emptyBody')">
        <UButton icon="i-lucide-plus" size="lg" color="neutral" @click="openNaming('new', $t('basket.firstListName'))">{{ $t('basket.newList') }}</UButton>
      </AppEmptyState>

      <div v-else class="grid gap-6 xl:grid-cols-[minmax(0,1fr)_320px]">
        <div class="flex min-w-0 flex-col gap-3">
          <p v-if="shopper" class="flex items-center gap-2 rounded-2xl bg-(--app-tint) px-4 py-3 text-sm font-medium text-(--app-on-tint)" role="status">
            <UIcon name="i-lucide-shopping-cart" class="size-5" />{{ $t('basket.isShopping', { name: shopper.name.split(' ')[0] }) }}
          </p>
          <form v-if="canEdit" class="flex flex-col gap-2 max-sm:sticky max-sm:bottom-[calc(1rem+env(safe-area-inset-bottom))] max-sm:z-20 max-sm:order-last" @submit.prevent="submit">
            <div class="flex gap-2">
              <UInput
                ref="entryInput"
                v-model="entry"
                size="xl"
                class="flex-1"
                :class="shake ? 'mi-shake' : ''"
                :placeholder="$t('basket.placeholder')"
                :aria-label="$t('basket.addLabel')"
                :ui="{ base: 'rounded-[14px] bg-(--ui-bg) shadow-sm' }"
                autocomplete="off"
                enterkeyhint="send"
              />
              <UButton type="submit" size="xl" color="neutral" :disabled="!preview.length" icon="i-lucide-arrow-up" :aria-label="$t('basket.add')" class="sm:hidden" />
              <UButton type="submit" size="xl" color="neutral" :disabled="!preview.length" class="max-sm:hidden">{{ $t('basket.addEnter') }}</UButton>
            </div>
            <!-- What the sentence gave, before it is added; otherwise names often used on this list. -->
            <p v-if="preview.length" class="flex flex-wrap items-center gap-1.5 text-[13px] text-(--ui-text-muted)" aria-live="polite">
              <span>{{ $t('basket.willAdd', { count: preview.length }, preview.length) }}</span>
              <span v-for="(p, n) in preview" :key="n" class="rounded-full bg-(--app-tint) px-2.5 py-0.5 font-medium text-(--app-on-tint)">{{ p.name }}<template v-if="p.quantity !== null"> · {{ qty(p) }}</template></span>
            </p>
            <p v-else-if="suggestions.length" class="flex flex-wrap items-center gap-1.5 text-[13px] text-(--ui-text-muted)">
              <span>{{ $t('basket.often') }}</span>
              <UButton v-for="s in suggestions" :key="s.name" size="xs" color="neutral" variant="outline" class="rounded-full" icon="i-lucide-plus" @click="send([{ name: s.name, quantity: null, unit: null }])">{{ say(s, 'name') }}</UButton>
            </p>
          </form>

          <ul v-if="remaining.length" class="overflow-hidden rounded-2xl border border-(--ui-border) bg-(--ui-bg)" :aria-label="$t('basket.toBuyList')">
            <li v-for="i in remaining" :key="i.id" class="group mi-rise flex min-h-14 items-center gap-3 border-b border-(--ui-border) px-3 last:border-b-0" :class="i.state ? 'opacity-70' : ''">
              <button
                type="button"
                role="checkbox"
                :aria-checked="false"
                class="flex size-11 shrink-0 items-center justify-center rounded-full"
                :disabled="!canEdit || !!i.state"
                :aria-label="$t('basket.markBought', { name: say(i, 'name') })"
                @click="setPurchased(i, true)"
              ><span class="size-6 rounded-full border-2 border-(--ui-border-accented) transition-colors group-hover:border-(--app-accent)" /></button>
              <span class="min-w-0 flex-1">
                <span class="block truncate text-[16px] font-medium text-(--ui-text-highlighted)"><bdi>{{ say(i, 'name') }}</bdi></span>
                <span v-if="i.state === 'pending'" class="text-[12.5px] text-(--ui-text-muted)">{{ $t('basket.sending') }}</span>
                <span v-else-if="i.state === 'failed'" class="text-[12.5px] text-(--fg-err)">{{ $t('basket.notSent') }}</span>
              </span>
              <Translation v-if="!i.state" app="basket" kind="item" :row="i" field="name" :can-edit="canEdit" icon />
              <span v-if="i.quantity !== null" class="rounded-full bg-(--app-tint) px-2 py-0.5 text-[12.5px] font-semibold tabular-nums text-(--app-on-tint)">{{ qty(i) }}</span>
              <UButton v-if="i.state === 'failed'" size="sm" color="neutral" variant="soft" icon="i-lucide-rotate-cw" @click="retry(i)">{{ $t('common.retry') }}</UButton>
              <CollabAvatar v-else-if="others.length" :person="i.added_by" size="xs" />
              <UButton v-if="canEdit && !i.state" icon="i-lucide-x" size="sm" color="neutral" variant="ghost" class="opacity-0 focus:opacity-100 group-hover:opacity-100 max-sm:opacity-100" :aria-label="$t('basket.removeItem', { name: say(i, 'name') })" @click="remove(i)" />
            </li>
          </ul>
          <p v-else class="rounded-2xl border border-dashed border-(--ui-border) px-4 py-8 text-center text-(--ui-text-muted)">
            {{ purchased.length ? $t('basket.allBought') : $t('basket.emptyList') }}
          </p>
        </div>

        <aside v-if="purchased.length" class="flex flex-col gap-3" :aria-label="$t('basket.inBasket')">
          <div class="rounded-2xl border border-(--ui-border) bg-(--ui-bg) p-4">
            <div class="mb-2 flex items-center justify-between">
              <h2 class="text-[12px] font-semibold uppercase tracking-[0.06em] text-(--ui-text-muted)">{{ $t('basket.inBasketCount', { count: f.number(purchased.length) }) }}</h2>
              <UButton v-if="canEdit" size="xs" color="neutral" variant="ghost" @click="clearPurchased">{{ $t('basket.clear') }}</UButton>
            </div>
            <ul>
              <li v-for="i in purchased" :key="i.id" class="flex min-h-12 items-center gap-3">
                <button
                  type="button"
                  role="checkbox"
                  :aria-checked="true"
                  class="flex size-11 shrink-0 items-center justify-center rounded-full"
                  :disabled="!canEdit"
                  :aria-label="$t('basket.markNotBought', { name: say(i, 'name') })"
                  @click="setPurchased(i, false)"
                ><span class="mi-cb flex size-6 items-center justify-center rounded-full bg-(--app-accent) text-white"><UIcon name="i-lucide-check" class="size-4" /></span></button>
                <span class="min-w-0 flex-1 truncate text-(--ui-text-muted) line-through"><bdi>{{ say(i, 'name') }}</bdi></span>
                <span v-if="i.quantity !== null" class="text-[12.5px] tabular-nums text-(--ui-text-muted)">{{ qty(i) }}</span>
                <CollabAvatar v-if="others.length" :person="i.purchased_by" size="xs" />
              </li>
            </ul>
          </div>
        </aside>
      </div>

      <template v-if="list" #fab>
        <UButton :loading="shoppingBusy" size="xl" color="neutral" :variant="shoppingMe ? 'soft' : 'solid'" class="rounded-full shadow-lg" icon="i-lucide-shopping-cart" @click="toggleShopping">
          {{ shoppingMe ? $t('basket.stopShopping') : $t('basket.startShopping') }}
        </UButton>
      </template>
    </AppFrame>

    <UModal v-model:open="namingOpen" :title="naming === 'rename' ? $t('basket.rename') : $t('basket.newList')">
      <template #body>
        <form v-if="naming" class="flex flex-col gap-4" @submit.prevent="saveName">
          <UFormField :label="$t('basket.listName')">
            <UInput v-model="listName" :dir="listName ? 'auto' : undefined" autofocus class="w-full" maxlength="140" />
            <Translation v-if="naming === 'rename' && list" app="basket" kind="list" :row="list" field="name" can-edit :edit="nameText" class="mt-1" />
          </UFormField>
          <div class="flex justify-end gap-2">
            <UButton color="neutral" variant="ghost" @click="naming = null">{{ $t('common.cancel') }}</UButton>
            <UButton type="submit" color="neutral" :disabled="!listName.trim()">{{ naming === 'rename' ? $t('common.save') : $t('basket.create') }}</UButton>
          </div>
        </form>
      </template>
    </UModal>
    <UModal v-model:open="deleting" :title="$t('basket.deleteTitle', { name: say(list, 'name') })" :description="$t('basket.deleteBody')">
      <template #footer>
        <div class="flex w-full justify-end gap-2">
          <UButton color="neutral" variant="ghost" @click="deleting = false">{{ $t('common.cancel') }}</UButton>
          <UButton color="error" @click="deleteList">{{ $t('basket.deleteList') }}</UButton>
        </div>
      </template>
    </UModal>
    <CollabShareModal
      v-if="list"
      v-model:open="sharing"
      app="basket"
      :base="`/basket/lists/${list.id}`"
      :title="say(list, 'name')"
      :owner="list.owner"
      :members="list.members"
      :role="list.role"
      @changed="loadList()"
      @left="afterLeave"
    />
  </AppGate>
</template>
