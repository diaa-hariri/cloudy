<script setup lang="ts">
// PIN entry of the locked folder (design 34): dots for the digits typed, a 3 × 4 keypad, and the keyboard
// (digits, Backspace). Emits the PIN once `length` digits are in; the parent clears it with `reset`.
const props = defineProps<{ length: number; label: string; error?: string | null; busy?: boolean }>()
const emit = defineEmits<{ complete: [pin: string] }>()
const { t } = useI18n()
const pin = ref('')
const shake = ref(false)

function press(d: string) {
  if (props.busy || pin.value.length >= props.length) return
  pin.value += d
  if (pin.value.length === props.length) emit('complete', pin.value)
}
function back() {
  if (!props.busy) pin.value = pin.value.slice(0, -1)
}
function onKey(e: KeyboardEvent) {
  if (e.metaKey || e.ctrlKey || e.altKey) return
  const target = e.target as HTMLElement | null
  if (target?.closest('input, textarea, [contenteditable="true"]')) return
  if (/^[0-9]$/.test(e.key)) {
    e.preventDefault()
    press(e.key)
  } else if (e.key === 'Backspace') {
    e.preventDefault()
    back()
  }
}
onMounted(() => window.addEventListener('keydown', onKey))
onBeforeUnmount(() => window.removeEventListener('keydown', onKey))
// A wrong PIN: the dots shake (not under reduced motion) and empty.
watch(
  () => props.error,
  (v) => {
    if (!v) return
    shake.value = true
    pin.value = ''
    setTimeout(() => (shake.value = false), 400)
  },
)
defineExpose({ reset: () => (pin.value = '') })
const keys = ['1', '2', '3', '4', '5', '6', '7', '8', '9']
</script>

<template>
  <div class="flex flex-col items-center" role="group" :aria-label="label">
    <div class="flex gap-4" :class="shake ? 'pin-shake' : ''" aria-hidden="true">
      <span
        v-for="i in length"
        :key="i"
        class="size-[18px] rounded-full border-2 transition-colors duration-150"
        :class="i <= pin.length ? 'border-(--ui-text-highlighted) bg-(--ui-text-highlighted)' : 'border-(--ui-text-highlighted)/70'"
      />
    </div>
    <p class="sr-only" role="status">{{ t('lens.locked.digitsTyped', { count: pin.length, total: length }) }}</p>
    <p v-if="error" class="mt-3 text-sm font-medium text-(--ui-error)" role="alert">{{ error }}</p>
    <div class="mt-6 grid grid-cols-3 gap-2.5" dir="ltr">
      <button
        v-for="k in keys"
        :key="k"
        type="button"
        class="h-[62px] w-[72px] rounded-[14px] bg-(--ui-bg-elevated) font-title text-2xl font-semibold text-(--ui-text-highlighted) transition-colors hover:bg-(--ui-bg-accented) focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-(--ui-primary) active:scale-[0.97] disabled:opacity-60"
        :disabled="busy"
        @click="press(k)"
      >
        {{ k }}
      </button>
      <span aria-hidden="true" />
      <button
        type="button"
        class="h-[62px] w-[72px] rounded-[14px] bg-(--ui-bg-elevated) font-title text-2xl font-semibold text-(--ui-text-highlighted) transition-colors hover:bg-(--ui-bg-accented) focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-(--ui-primary) active:scale-[0.97] disabled:opacity-60"
        :disabled="busy"
        @click="press('0')"
      >
        0
      </button>
      <button
        type="button"
        class="grid h-[62px] w-[72px] place-items-center rounded-[14px] text-(--ui-text-muted) transition-colors hover:bg-(--ui-bg-elevated) hover:text-(--ui-text-highlighted) focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-(--ui-primary) disabled:opacity-60"
        :disabled="busy || !pin.length"
        :aria-label="t('lens.locked.erase')"
        @click="back"
      >
        <UIcon name="i-lucide-x" class="size-5" />
      </button>
    </div>
  </div>
</template>

<style scoped>
.pin-shake { animation: pin-shake 0.36s cubic-bezier(.36,.07,.19,.97); }
@keyframes pin-shake {
  20%, 60% { transform: translateX(-6px); }
  40%, 80% { transform: translateX(6px); }
}
@media (prefers-reduced-motion: reduce) { .pin-shake { animation: none; } }
:global(.reduce-motion) .pin-shake { animation: none; }
</style>
