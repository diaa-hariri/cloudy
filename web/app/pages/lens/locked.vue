<script setup lang="ts">
import { isProblem } from '~/utils/problem'
import type { LensLockedStatus } from '~/utils/types'

// Locked folder (designs 34 and 35). Items moved here leave the timeline, albums, search, people, places,
// memories and shared links; they are shown only here, after the PIN unlocked the folder for this session.
// The folder locks again when this page is left (and on the server after 15 minutes without use).
definePageMeta({ layout: 'app' })
const { t } = useI18n()
useHead({ title: () => `${t('lens.locked.title')} · ${t('apps.lens.name')}` })
const lens = useLens()
const toast = useToast()
const errorText = useErrorText()
const csrf = useState<string | null>('csrf')

const status = ref<LensLockedStatus | null>(null)
const failed = ref(false)
async function load() {
  try {
    status.value = await lens.locked()
    failed.value = false
  } catch {
    failed.value = true
  }
}
onMounted(load)

// Unlock.
const pad = ref<{ reset: () => void } | null>(null)
const busy = ref(false)
const pinError = ref<string | null>(null)
async function unlock(pin: string) {
  busy.value = true
  pinError.value = null
  try {
    status.value = await lens.unlock(pin)
    lens.changed()
  } catch (e) {
    if (isProblem(e) && e.code === 'pin_incorrect') {
      const left = Number(e.extra.attempts_left ?? 0)
      pinError.value = left ? t('lens.locked.wrongPin', { count: left }) : t('lens.locked.tooMany')
    } else pinError.value = errorText(e)
    pad.value?.reset()
  } finally {
    busy.value = false
  }
}

// Set-up, or a new PIN (forgotten or changed): the PIN twice, then the account password.
const setting = ref(false)
const step = ref<'pin' | 'confirm' | 'password'>('pin')
const first = ref('')
const chosen = ref('')
const password = ref('')
const setupError = ref<string | null>(null)
const length = ref(4)
function startSetup() {
  setting.value = true
  step.value = 'pin'
  first.value = chosen.value = password.value = ''
  setupError.value = null
}
function onSetupPin(pin: string) {
  if (step.value === 'pin') {
    first.value = pin
    step.value = 'confirm'
    setupError.value = null
  } else if (pin === first.value) {
    chosen.value = pin
    step.value = 'password'
  } else {
    setupError.value = t('lens.locked.mismatch')
    step.value = 'pin'
  }
}
async function savePin() {
  busy.value = true
  setupError.value = null
  try {
    status.value = await lens.setPin(chosen.value, password.value)
    setting.value = false
    toast.add({ title: t('lens.locked.pinSaved'), color: 'success', icon: 'i-lucide-shield-check' })
    lens.changed()
  } catch (e) {
    setupError.value = errorText(e, { password_incorrect: t('lens.locked.passwordWrong') })
  } finally {
    busy.value = false
    password.value = ''
  }
}

async function lockNow() {
  status.value = await lens.lock().catch(() => status.value)
  lens.changed()
}
// Leaving the page locks the folder: in the app, and when the tab is closed or reloaded (a request that
// outlives the page; the API client cancels its own requests at that moment).
function lockOnExit() {
  if (!status.value?.unlocked) return
  fetch('/api/cloudy/v1/lens/locked/lock', {
    method: 'POST',
    keepalive: true,
    credentials: 'same-origin',
    headers: csrf.value ? { 'X-Frappe-CSRF-Token': csrf.value } : {},
  }).catch(() => {})
}
onMounted(() => window.addEventListener('pagehide', lockOnExit))
onBeforeUnmount(() => {
  window.removeEventListener('pagehide', lockOnExit)
  if (status.value?.unlocked) lens.lock().catch(() => {})
})
</script>

<template>
  <LensGate>
    <LensLibrary v-if="status?.unlocked && !setting" view="locked" :title="$t('lens.locked.title')">
      <template #actions>
        <UButton color="neutral" variant="ghost" icon="i-lucide-key-round" @click="startSetup">{{ $t('lens.locked.changePin') }}</UButton>
        <UButton color="neutral" icon="i-lucide-shield" size="lg" class="rounded-control px-4" @click="lockNow">{{ $t('lens.locked.lock') }}</UButton>
      </template>
      <template #header>
        <div class="mb-6 flex items-center gap-4 rounded-2xl border border-(--ui-border) bg-(--ui-bg) px-[18px] py-4">
          <span class="grid size-10 shrink-0 place-items-center rounded-xl bg-violet-500/12 text-violet-600 dark:text-violet-300"><UIcon name="i-lucide-shield" class="size-5" /></span>
          <div class="min-w-0">
            <p class="font-semibold text-(--ui-text-highlighted)">{{ $t('lens.locked.unlockedTitle') }}</p>
            <p class="text-sm text-(--ui-text-muted)">{{ $t('lens.locked.unlockedBody') }}</p>
          </div>
        </div>
      </template>
    </LensLibrary>
    <LensFrame v-else>
      <div v-if="failed && !status" class="py-24 text-center">
        <p class="text-sm text-(--ui-text-muted)">{{ $t('common.unavailable') }}</p>
        <UButton class="mt-4" color="neutral" variant="outline" icon="i-lucide-rotate-ccw" @click="load">{{ $t('common.retry') }}</UButton>
      </div>
      <div v-else-if="!status" class="flex justify-center py-24" role="status"><UIcon name="i-lucide-loader-circle" class="size-6 animate-spin text-(--ui-text-muted)" /><span class="sr-only">{{ $t('common.loading') }}</span></div>
      <section v-else class="pop mx-auto mt-4 max-w-[420px] rounded-[22px] border border-(--ui-border) bg-(--ui-bg) px-8 py-9 text-center shadow-[0_24px_60px_-28px_var(--cloudy-shadow)] sm:mt-[44px]" aria-labelledby="locked-title">
        <span class="mx-auto grid size-16 place-items-center rounded-2xl bg-(--ui-text-highlighted) text-(--ui-bg)"><UIcon name="i-lucide-shield" class="size-7" /></span>
        <h1 id="locked-title" class="mt-5 font-title text-[26px] font-semibold tracking-[-0.03em] text-(--ui-text-highlighted)">{{ $t('lens.locked.title') }}</h1>
        <p class="mx-auto mt-2 max-w-[340px] text-[14.5px] leading-relaxed text-(--ui-text-muted)">{{ $t('lens.locked.intro') }}</p>

        <!-- Set-up or new PIN -->
        <template v-if="setting || !status.configured">
          <template v-if="!setting">
            <UButton class="mt-7" size="lg" icon="i-lucide-shield-plus" @click="startSetup">{{ $t('lens.locked.setUp') }}</UButton>
          </template>
          <template v-else-if="step !== 'password'">
            <p class="mt-6 mb-4 text-sm font-medium text-(--ui-text-highlighted)">{{ step === 'pin' ? $t('lens.locked.choosePin', { count: length }) : $t('lens.locked.confirmPin') }}</p>
            <LensPinPad :key="step" :length="length" :label="step === 'pin' ? $t('lens.locked.choosePin', { count: length }) : $t('lens.locked.confirmPin')" :error="setupError" @complete="onSetupPin" />
            <div class="mt-5 flex justify-center gap-2">
              <UButton v-if="step === 'pin'" color="neutral" variant="ghost" size="sm" @click="length = length === 4 ? 6 : 4">{{ length === 4 ? $t('lens.locked.useSix') : $t('lens.locked.useFour') }}</UButton>
              <UButton v-if="status.configured" color="neutral" variant="ghost" size="sm" @click="setting = false">{{ $t('common.cancel') }}</UButton>
            </div>
          </template>
          <form v-else class="mt-6 text-start" @submit.prevent="savePin">
            <UFormField :label="$t('lens.locked.passwordLabel')" :help="$t('lens.locked.passwordHelp')" :error="setupError || undefined">
              <PasswordInput v-model="password" autocomplete="current-password" class="w-full" autofocus />
            </UFormField>
            <div class="mt-5 flex justify-end gap-2">
              <UButton color="neutral" variant="ghost" @click="startSetup">{{ $t('common.back') }}</UButton>
              <UButton type="submit" :loading="busy" :disabled="!password">{{ $t('lens.locked.savePin') }}</UButton>
            </div>
          </form>
        </template>

        <!-- Unlock -->
        <template v-else>
          <div class="mt-6">
            <LensPinPad ref="pad" :length="status.pin_length || 4" :label="$t('lens.locked.enterPin')" :error="pinError" :busy="busy" @complete="unlock" />
          </div>
          <UButton class="mt-5" color="neutral" variant="link" size="sm" @click="startSetup">{{ $t('lens.locked.forgot') }}</UButton>
        </template>
      </section>
    </LensFrame>
  </LensGate>
</template>
